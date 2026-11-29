import csv
import hashlib
import io
import json
import logging
import os
import re
import socket
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlalchemy import String, cast, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import keycloak, parsers, storage, worker
from .auth import Ctx, ctx
from .db import get_db
from .models import Asset, AuditLog, Channel, Program, ProgramMember, Run, User

app = FastAPI(title="REDline API", version="0.2.0")

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("redline.access")


@app.middleware("http")
async def access_log(request: Request, call_next):
    """Structured JSON access log + X-Request-ID echoed back (correlate UI errors with server logs)."""
    rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex
    t0 = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["x-request-id"] = rid
        return response
    finally:
        log.info(json.dumps({"ts": time.time(), "rid": rid, "method": request.method, "path": request.url.path,
                             "status": status, "ms": round((time.perf_counter() - t0) * 1000, 1),
                             "ip": request.client.host if request.client else ""}))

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


# ---------- runs (P1 data core) ----------

WRITE_ROLES = {"program_lead", "test_engineer"}


def _run(db: Session, c: Ctx, run_id: uuid.UUID) -> tuple[Run, str | None]:
    r = db.scalar(select(Run).where(Run.id == run_id, Run.org_id == c.org.id))
    if r is None:
        raise HTTPException(404, "run not found")
    _, role = _program(db, c, r.program_id)
    _deny_external(c, role)
    return r, role


def _deny_external(c: Ctx, role: str | None):
    # ponytail: external viewers get data only through explicit grants (Share Portal, P5) — none exist yet.
    if role == "external_viewer" and "org_admin" not in c.roles:
        raise HTTPException(403, "external viewers can only see explicitly shared datasets")


def _can_write(c: Ctx, role: str | None):
    if "org_admin" not in c.roles and role not in WRITE_ROLES:
        raise HTTPException(403, "only program leads and test engineers can upload or re-parse")


def _run_out(r: Run, duplicate: bool = False):
    dur = (r.t_end_ns - r.t_start_ns) / 1e9 if r.t_start_ns is not None else None
    return {"id": r.id, "program_id": r.program_id, "name": r.name, "status": r.status, "error": r.error,
            "filename": r.filename, "format": r.format, "sha256": r.sha256, "size_bytes": r.size_bytes,
            "duration_s": dur, "sample_count": r.sample_count, "created_at": r.created_at, "duplicate": duplicate,
            "asset_id": r.asset_id, "tags": r.tags or [], "notes": r.notes or ""}


@app.post("/programs/{program_id}/runs", status_code=201)
def upload_run(program_id: uuid.UUID, response: Response, file: UploadFile = File(...),
               dbc: UploadFile | None = File(None),
               name: str = Form("", max_length=200), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    filename = os.path.basename(file.filename or "upload")
    fmt = parsers.detect(filename)
    if fmt is None:
        raise HTTPException(415, f"unsupported file type; supported: {', '.join(sorted(parsers.FORMATS))}")
    if fmt in parsers.NEEDS_DBC and not (dbc and dbc.filename):
        raise HTTPException(422, "CAN logs (.log/.blf) need a DBC file to decode signals")
    h, size = hashlib.sha256(), 0
    while chunk := file.file.read(8 * 1024 * 1024):
        h.update(chunk)
        size += len(chunk)
    sha = h.hexdigest()
    existing = db.scalar(select(Run).where(Run.program_id == p.id, Run.sha256 == sha))
    if existing:  # idempotent: same bytes in same program → same run
        response.status_code = 200
        return _run_out(existing, duplicate=True)
    file.file.seek(0)
    run = Run(id=uuid.uuid4(), org_id=c.org.id, program_id=p.id, name=name or filename.rsplit(".", 1)[0],
              filename=filename, format=fmt, sha256=sha, size_bytes=size, status="queued", error="",
              sample_count=0, created_by=c.user.id)
    run.object_key = f"{c.org.id}/{p.id}/{run.id}/{re.sub(r'[^A-Za-z0-9._-]', '_', filename)}"
    storage.put_raw(run.object_key, file.file, size, sha)
    if fmt in parsers.NEEDS_DBC:
        raw = dbc.file.read()
        run.dbc_key = f"{c.org.id}/{p.id}/{run.id}/decode.dbc"
        storage.put_raw(run.dbc_key, io.BytesIO(raw), len(raw), hashlib.sha256(raw).hexdigest())
    db.add(run)
    c.audit(db, "run.upload", "run", run.id, program=str(p.id), filename=filename, sha256=sha, size=size)
    db.commit()
    worker.enqueue(run.id)
    return _run_out(run)


@app.get("/programs/{program_id}/runs")
def list_runs(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    return [_run_out(r) for r in db.scalars(select(Run).where(Run.program_id == p.id).order_by(Run.created_at.desc()))]


@app.get("/runs/{run_id}")
def get_run(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    chans = db.scalars(select(Channel).where(Channel.run_id == r.id).order_by(Channel.name))
    return {**_run_out(r), "channels": [{"id": ch.id, "name": ch.name, "unit": ch.unit, "sample_count": ch.sample_count,
                                         "v_min": ch.v_min, "v_max": ch.v_max, "v_mean": ch.v_mean} for ch in chans]}


@app.post("/runs/{run_id}/reparse", status_code=202)
def reparse_run(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    r.status, r.error = "queued", ""
    c.audit(db, "run.reparse", "run", r.id)
    db.commit()
    worker.enqueue(r.id)
    return _run_out(r)


@app.get("/runs/{run_id}/data")
def run_data(run_id: uuid.UUID, channels: str, t0: float | None = None, t1: float | None = None,
             max_points: int = Query(2000, ge=10, le=20000), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Min/max-downsampled samples. t0/t1 and returned t are seconds relative to run start."""
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    try:
        ids = [uuid.UUID(x) for x in channels.split(",") if x][:20]
    except ValueError:
        raise HTTPException(422, "channels must be comma-separated UUIDs") from None
    known = set(db.scalars(select(Channel.id).where(Channel.run_id == r.id, Channel.id.in_(ids))))
    if not ids or known != set(ids):
        raise HTTPException(404, "channel not found in this run")
    a = r.t_start_ns + int((t0 or 0) * 1e9)
    b = r.t_start_ns + int(t1 * 1e9) if t1 is not None else r.t_end_ns
    data = storage.downsample(r.id, ids, a, max(b, a + 1), max_points)
    return {"t0": (a - r.t_start_ns) / 1e9, "t1": (b - r.t_start_ns) / 1e9,
            "channels": {k: {"t": [(t - r.t_start_ns) / 1e9 for t in d["t_ns"]], "min": d["min"], "max": d["max"]}
                         for k, d in data.items()}}


# ---------- connected data: assets, run metadata, home, search, fleet ----------

AssetKind = Literal["vehicle", "motor", "sensor", "ground_station", "spacecraft", "vessel", "other"]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class AssetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: AssetKind = "vehicle"
    serial: str = Field("", max_length=100)


class RunPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    notes: str | None = Field(None, max_length=10_000)
    tags: list[Tag] | None = Field(None, max_length=20)
    asset_id: uuid.UUID | None = None


def _readable_programs(db: Session, c: Ctx) -> list[uuid.UUID]:
    """Programs whose data the caller may read: all in org for admins, else memberships (not external viewers)."""
    q = select(Program.id).where(Program.org_id == c.org.id)
    if "org_admin" not in c.roles:
        q = q.join(ProgramMember, ProgramMember.program_id == Program.id).where(
            ProgramMember.user_id == c.user.id, ProgramMember.role != "external_viewer")
    return list(db.scalars(q))


def _asset_out(a: Asset, runs: int = 0):
    return {"id": a.id, "name": a.name, "kind": a.kind, "serial": a.serial, "created_at": a.created_at, "runs": runs}


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@app.get("/assets")
def list_assets(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    pids = _readable_programs(db, c)
    counts = dict(db.execute(select(Run.asset_id, func.count())
                             .where(Run.program_id.in_(pids), Run.asset_id.is_not(None)).group_by(Run.asset_id)).all())
    return [_asset_out(a, counts.get(a.id, 0))
            for a in db.scalars(select(Asset).where(Asset.org_id == c.org.id).order_by(Asset.name))]


@app.post("/assets", status_code=201)
def create_asset(body: AssetIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    c.require("org_admin", "program_lead", "test_engineer")
    a = Asset(org_id=c.org.id, name=body.name, kind=body.kind, serial=body.serial)
    db.add(a)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "asset name already exists") from None
    c.audit(db, "asset.create", "asset", a.id, name=a.name, kind=a.kind, serial=a.serial)
    db.commit()
    return _asset_out(a)


@app.patch("/runs/{run_id}")
def patch_run(run_id: uuid.UUID, body: RunPatch, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("asset_id") is not None:
        if db.scalar(select(Asset.id).where(Asset.id == changes["asset_id"], Asset.org_id == c.org.id)) is None:
            raise HTTPException(404, "asset not found")
    if "tags" in changes:
        changes["tags"] = sorted(set(changes["tags"] or []))
    for k, v in changes.items():
        setattr(r, k, v)
    c.audit(db, "run.update", "run", r.id, **{k: str(v) for k, v in changes.items()})
    db.commit()
    return _run_out(r)


@app.get("/home")
def home(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Dashboard: counts + recent runs across everything the caller can read."""
    pids = _readable_programs(db, c)
    in_scope = Run.program_id.in_(pids)
    by_status = dict(db.execute(select(Run.status, func.count()).where(in_scope).group_by(Run.status)).all())
    names = dict(db.execute(select(Program.id, Program.name).where(Program.id.in_(pids))).all())
    recent = db.scalars(select(Run).where(in_scope).order_by(Run.created_at.desc()).limit(12))
    return {
        "stats": {"programs": len(pids), "runs": sum(by_status.values()), "failed": by_status.get("failed", 0),
                  "processing": by_status.get("queued", 0) + by_status.get("parsing", 0),
                  "samples": db.scalar(select(func.coalesce(func.sum(Run.sample_count), 0)).where(in_scope)),
                  "assets": db.scalar(select(func.count()).select_from(Asset).where(Asset.org_id == c.org.id))},
        "recent_runs": [{**_run_out(r), "program_name": names.get(r.program_id, "")} for r in recent],
    }


@app.get("/search")
def search(q: str = Query(min_length=1, max_length=100), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    pids, like = _readable_programs(db, c), _like(q)

    def m(col):
        return col.ilike(like, escape="\\")

    programs = db.scalars(select(Program).where(Program.id.in_(pids), m(Program.name)).limit(8))
    runs = db.scalars(select(Run).where(Run.program_id.in_(pids), or_(m(Run.name), m(Run.filename),
                                                                       m(cast(Run.tags, String))))
                      .order_by(Run.created_at.desc()).limit(10))
    chans = db.execute(select(Channel.id, Channel.name, Channel.unit, Run.id, Run.name)
                       .join(Run, Run.id == Channel.run_id).where(Run.program_id.in_(pids), m(Channel.name))
                       .order_by(Run.created_at.desc()).limit(10))
    assets = db.scalars(select(Asset).where(Asset.org_id == c.org.id, or_(m(Asset.name), m(Asset.serial))).limit(6))
    return {"programs": [{"id": p.id, "name": p.name} for p in programs],
            "runs": [{"id": r.id, "name": r.name, "status": r.status, "tags": r.tags or []} for r in runs],
            "channels": [{"id": i, "name": n, "unit": u, "run_id": rid, "run_name": rn} for i, n, u, rid, rn in chans],
            "assets": [_asset_out(a) for a in assets]}


@app.get("/fleet/trend")
def fleet_trend(channel: str = Query(min_length=1, max_length=255), asset_id: uuid.UUID | None = None,
                c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """One channel's per-run summary (min/mean/max) over time, e.g. motor temperature creep on one vehicle."""
    pids = _readable_programs(db, c)
    q = (select(Run.id, Run.name, Run.created_at, Run.asset_id, Channel.v_min, Channel.v_mean, Channel.v_max,
                Channel.unit).join(Channel, Channel.run_id == Run.id)
         .where(Run.program_id.in_(pids), Run.status == "ready", Channel.name == channel).order_by(Run.created_at))
    if asset_id:
        q = q.where(Run.asset_id == asset_id)
    return [{"run_id": i, "run_name": n, "at": at, "asset_id": a, "min": lo, "mean": mn, "max": hi, "unit": u}
            for i, n, at, a, lo, mn, hi, u in db.execute(q)]
