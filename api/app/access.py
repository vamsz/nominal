"""Shared access rules: org scoping, program membership, role checks. Deny by default."""

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import Ctx
from .models import Program, ProgramMember, Run

WRITE_ROLES = {"program_lead", "test_engineer"}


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


def _run(db: Session, c: Ctx, run_id: uuid.UUID) -> tuple[Run, str | None]:
    r = db.scalar(select(Run).where(Run.id == run_id, Run.org_id == c.org.id))
    if r is None:
        raise HTTPException(404, "run not found")
    _, role = _program(db, c, r.program_id)
    _deny_external(c, role)
    return r, role


def _deny_external(c: Ctx, role: str | None):
    # External viewers never read program data directly; only what a Share grant gives them (share.py, /shared/*).
    if role == "external_viewer" and "org_admin" not in c.roles:
        raise HTTPException(403, "external viewers can only see explicitly shared datasets")


def _deny_external_org(c: Ctx):
    """Org-wide reads (assets, fleet, vessel records): external viewers only ever see what a Share grant gives them."""
    if not (c.roles - {"external_viewer"}):
        raise HTTPException(403, "external viewers can only see explicitly shared datasets")


def _can_write(c: Ctx, role: str | None):
    if "org_admin" not in c.roles and role not in WRITE_ROLES:
        raise HTTPException(403, "only program leads and test engineers can upload or re-parse")


def _run_out(r: Run, duplicate: bool = False):
    dur = (r.t_end_ns - r.t_start_ns) / 1e9 if r.t_start_ns is not None else None
    return {"id": r.id, "program_id": r.program_id, "name": r.name, "status": r.status, "error": r.error,
            "filename": r.filename, "format": r.format, "sha256": r.sha256, "size_bytes": r.size_bytes,
            "duration_s": dur, "sample_count": r.sample_count, "created_at": r.created_at, "duplicate": duplicate,
            "asset_id": r.asset_id, "tags": r.tags or [], "notes": r.notes or "",
            "started_at_utc": _utc_start(r)}


def _readable_programs(db: Session, c: Ctx) -> list[uuid.UUID]:
    """Programs whose data the caller may read: all in org for admins, else memberships (not external viewers)."""
    q = select(Program.id).where(Program.org_id == c.org.id)
    if "org_admin" not in c.roles:
        q = q.join(ProgramMember, ProgramMember.program_id == Program.id).where(
            ProgramMember.user_id == c.user.id, ProgramMember.role != "external_viewer")
    return list(db.scalars(q))


def _utc_start(r: Run) -> str | None:
    off = (r.meta or {}).get("utc_offset_ns")
    if off is None or r.t_start_ns is None:
        return None
    return datetime.fromtimestamp((r.t_start_ns + off) / 1e9, UTC).isoformat()
