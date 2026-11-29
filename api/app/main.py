import csv
import io
import os
import socket
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import keycloak
from .auth import Ctx, ctx
from .db import get_db
from .models import AuditLog, Program, ProgramMember, User

app = FastAPI(title="REDline API", version="0.1.0")

CLICKHOUSE_URL = os.environ.get("CLICKHOUSE_URL", "http://localhost:8123")
MINIO_URL = os.environ.get("MINIO_URL", "http://localhost:9000")
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")

MemberRole = Literal["program_lead", "test_engineer", "analyst", "external_viewer"]


class ProgramIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)


class MemberIn(BaseModel):
    email: EmailStr
    role: MemberRole


class InviteIn(BaseModel):
    email: EmailStr
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field("", max_length=100)
    role: Literal["org_admin", "program_lead", "test_engineer", "analyst", "external_viewer"]


# ---------- health ----------

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    db.execute(text("select 1"))
    return {"status": "ready"}


def _probe(name: str, target: str, check) -> dict:
    t0 = time.perf_counter()
    try:
        detail = check() or "ok"
        ok = True
    except Exception as e:  # report, never raise: this is a status page
        detail, ok = f"{type(e).__name__}: {e}"[:200], False
    return {"name": name, "target": target, "ok": ok, "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "detail": detail}


def _http(url: str, expect: str = ""):
    with urllib.request.urlopen(url, timeout=2) as r:
        body = r.read(200).decode(errors="replace").strip()
    if expect and expect not in body:
        raise RuntimeError(f"unexpected response: {body[:60]}")
    return f"HTTP {r.status}"


def _redis_ping():
    with socket.create_connection((REDIS_HOST, 6379), timeout=2) as s:
        s.sendall(b"PING\r\n")
        reply = s.recv(64)
    if not reply.startswith(b"+PONG"):
        raise RuntimeError(reply[:60].decode(errors="replace"))
    return "PONG"


@app.get("/system/status")
def system_status(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Live connectivity of every backing service, as seen from the API container."""
    c.require("org_admin")
    def pg_check():
        db.execute(text("select 1"))
        return f"{db.bind.dialect.name} {'.'.join(map(str, db.bind.dialect.server_version_info or ()))}"

    pg = _probe("PostgreSQL", "metadata DB", pg_check)
    checks = [
        ("Keycloak", keycloak.BASE, lambda: _http(f"{keycloak.BASE}/realms/{keycloak.REALM}", '"realm"')),
        ("ClickHouse", CLICKHOUSE_URL, lambda: _http(f"{CLICKHOUSE_URL}/ping", "Ok")),
        ("MinIO", MINIO_URL, lambda: _http(f"{MINIO_URL}/minio/health/live")),
        ("Redis", f"{REDIS_HOST}:6379", _redis_ping),
    ]
    with ThreadPoolExecutor(len(checks)) as ex:
        rest = list(ex.map(lambda a: _probe(*a), checks))
    return {"api": {"version": app.version, "ok": True}, "services": [pg, *rest]}


# ---------- me ----------

@app.get("/me")
def me(c: Ctx = Depends(ctx)):
    return {"id": c.user.id, "email": c.user.email, "name": c.user.name, "org": c.org.slug, "roles": sorted(c.roles)}


@app.post("/me/login", status_code=204)
def login(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Web calls this right after the OIDC redirect so logins land in our audit log."""
    c.audit(db, "auth.login", "user", c.user.id)
    db.commit()


# ---------- users (invite-only) ----------

@app.get("/users")
def list_users(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    c.require("org_admin")
    users = db.scalars(select(User).where(User.org_id == c.org.id).order_by(User.email))
    return [{"id": u.id, "email": u.email, "name": u.name, "created_at": u.created_at} for u in users]


@app.post("/users/invite", status_code=201)
def invite_user(body: InviteIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    c.require("org_admin")
    email = body.email.lower()
    try:
        kc_id, temp_pw = keycloak.invite(email, body.first_name, body.last_name, body.role, c.org.slug)
    except keycloak.Conflict:
        raise HTTPException(409, "an account with this email already exists") from None
    # Pre-provision so they can be added to programs before first sign-in (sub = Keycloak user id).
    u = User(org_id=c.org.id, sub=kc_id, email=email, name=f"{body.first_name} {body.last_name}".strip())
    db.add(u)
    db.flush()
    c.audit(db, "user.invite", "user", u.id, email=email, role=body.role, emailed=temp_pw is None)
    db.commit()
    return {"id": u.id, "email": email, "name": u.name, "role": body.role, "temporary_password": temp_pw}


# ---------- programs ----------

def _program(db: Session, c: Ctx, program_id: uuid.UUID) -> tuple[Program, str | None]:
    """Program in caller's org + caller's member role. 404 if no access (don't leak existence)."""
    p = db.scalar(select(Program).where(Program.id == program_id, Program.org_id == c.org.id))
    if p is None:
        raise HTTPException(404, "program not found")
    role = db.scalar(select(ProgramMember.role).where(ProgramMember.program_id == p.id,
                                                      ProgramMember.user_id == c.user.id))
    if role is None and "org_admin" not in c.roles:
        raise HTTPException(404, "program not found")
    return p, role


def _out(p: Program, role: str | None = None):
    return {"id": p.id, "name": p.name, "description": p.description, "created_at": p.created_at, "my_role": role}


@app.get("/programs")
def list_programs(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    q = (select(Program, ProgramMember.role).outerjoin(
        ProgramMember, (ProgramMember.program_id == Program.id) & (ProgramMember.user_id == c.user.id))
        .where(Program.org_id == c.org.id).order_by(Program.created_at.desc()))
    if "org_admin" not in c.roles:
        q = q.where(ProgramMember.user_id == c.user.id)
    return [_out(p, r) for p, r in db.execute(q)]


@app.post("/programs", status_code=201)
def create_program(body: ProgramIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    c.require("org_admin", "program_lead")
    p = Program(org_id=c.org.id, name=body.name, description=body.description, created_by=c.user.id)
    db.add(p)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "program name already exists") from None
    db.add(ProgramMember(program_id=p.id, user_id=c.user.id, role="program_lead"))
    c.audit(db, "program.create", "program", p.id, name=p.name)
    db.commit()
    return _out(p, "program_lead")


@app.get("/programs/{program_id}")
def get_program(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return _out(*_program(db, c, program_id))


@app.get("/programs/{program_id}/members")
def list_members(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _program(db, c, program_id)
    rows = db.execute(select(User, ProgramMember.role).join(ProgramMember, ProgramMember.user_id == User.id)
                      .where(ProgramMember.program_id == p.id).order_by(User.email))
    return [{"user_id": u.id, "email": u.email, "name": u.name, "role": r} for u, r in rows]


def _can_manage(c: Ctx, role: str | None):
    if "org_admin" not in c.roles and role != "program_lead":
        raise HTTPException(403, "only org admin or program lead can manage members")


@app.post("/programs/{program_id}/members", status_code=201)
def add_member(program_id: uuid.UUID, body: MemberIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_manage(c, role)
    # Same-org only. Users exist once invited (or after first sign-in).
    u = db.scalar(select(User).where(User.org_id == c.org.id, User.email == body.email.lower()))
    if u is None:
        raise HTTPException(404, "user not found in your org — invite them first (People page)")
    m = db.get(ProgramMember, (p.id, u.id))
    if m:
        m.role = body.role
    else:
        db.add(ProgramMember(program_id=p.id, user_id=u.id, role=body.role))
    c.audit(db, "program.member.set", "program", p.id, user=u.email, role=body.role)
    db.commit()
    return {"user_id": u.id, "email": u.email, "name": u.name, "role": body.role}


@app.delete("/programs/{program_id}/members/{user_id}", status_code=204)
def remove_member(program_id: uuid.UUID, user_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_manage(c, role)
    m = db.get(ProgramMember, (p.id, user_id))
    if m is None:
        raise HTTPException(404, "member not found")
    db.delete(m)
    c.audit(db, "program.member.remove", "program", p.id, user_id=str(user_id))
    db.commit()


# ---------- audit ----------

AUDIT_COLS = ["id", "at", "actor_email", "actor_sub", "action", "target_type", "target_id", "ip", "detail"]


def _audit_rows(db: Session, c: Ctx, limit: int):
    c.require("org_admin")
    return db.scalars(select(AuditLog).where(AuditLog.org_id == c.org.id)
                      .order_by(AuditLog.id.desc()).limit(limit)).all()


@app.get("/audit")
def audit_list(limit: int = 200, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return [{k: getattr(a, k) for k in AUDIT_COLS} for a in _audit_rows(db, c, min(limit, 1000))]


@app.get("/audit/export.csv")
def audit_export(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    # ponytail: in-memory CSV capped at 100k rows; stream + date-range filter when orgs exceed that.
    rows = _audit_rows(db, c, 100_000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(AUDIT_COLS)
    for a in rows:
        w.writerow([getattr(a, k) for k in AUDIT_COLS])
    c.audit(db, "audit.export", rows=len(rows))
    db.commit()
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"content-disposition": "attachment; filename=audit.csv"})
