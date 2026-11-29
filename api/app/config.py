"""Config Tracker: which hardware, firmware and parameters a run used, and what changed between two runs
(or since the previous run on the same vehicle). Parameters come from the log itself (PX4 ULog stores all of
them at boot plus every in-flight change)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Run

router = APIRouter()
IDENTITY = (("hardware", "ver_hw"), ("hardware_subtype", "ver_hw_subtype"), ("firmware", "ver_sw_release"),
            ("firmware_git", "ver_sw"), ("firmware_branch", "ver_sw_branch"), ("board_id", "sys_uuid"),
            ("os", "sys_os_name"), ("os_version", "sys_os_ver"), ("airframe", "sys_airframe"))


def config_of(r: Run) -> dict:
    meta = r.meta or {}
    info = meta.get("info", {})
    rel = (lambda t: (t - r.t_start_ns) / 1e9 if r.t_start_ns is not None else None)  # noqa: E731
    return {"run_id": r.id, "run": r.name, "identity": {k: info.get(src) for k, src in IDENTITY if info.get(src)},
            "parameters": meta.get("parameters", {}), "captured": "parameters" in meta,
            "changes": [{"t": rel(c["t_ns"]), "name": c["name"], "value": c["value"]}
                        for c in meta.get("param_changes", [])]}


def diff(a: dict, b: dict) -> dict:
    """a = this run, b = the run compared against."""
    pa, pb = a["parameters"], b["parameters"]
    changed = sorted(({"name": k, "this": pa[k], "other": pb[k]} for k in pa.keys() & pb.keys() if pa[k] != pb[k]),
                     key=lambda x: x["name"])
    ids = sorted(a["identity"].keys() | b["identity"].keys())
    return {"this": {"run_id": a["run_id"], "run": a["run"]}, "other": {"run_id": b["run_id"], "run": b["run"]},
            "identity": [{"field": k, "this": a["identity"].get(k), "other": b["identity"].get(k)} for k in ids
                         if a["identity"].get(k) != b["identity"].get(k)],
            "changed": changed,
            "only_this": [{"name": k, "value": pa[k]} for k in sorted(pa.keys() - pb.keys())],
            "only_other": [{"name": k, "value": pb[k]} for k in sorted(pb.keys() - pa.keys())],
            "same": sum(1 for k in pa.keys() & pb.keys() if pa[k] == pb[k])}


def previous_run(db: Session, r: Run) -> Run | None:
    """The run before this one on the same vehicle: same asset, else same board ID in the file."""
    board = (r.meta or {}).get("info", {}).get("sys_uuid")
    q = select(Run).where(Run.org_id == r.org_id, Run.id != r.id, Run.status == "ready",
                          Run.created_at < r.created_at).order_by(Run.created_at.desc())
    for cand in db.scalars(q.limit(200)):
        same_asset = r.asset_id is not None and cand.asset_id == r.asset_id
        same_board = board and (cand.meta or {}).get("info", {}).get("sys_uuid") == board
        if same_asset or same_board:
            return cand
    return None


@router.get("/runs/{run_id}/config")
def run_config(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    prev = previous_run(db, r)
    return {**config_of(r), "previous": {"run_id": prev.id, "run": prev.name} if prev else None}


@router.get("/runs/{run_id}/config/diff")
def run_config_diff(run_id: uuid.UUID, against: str, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """against = a run id, or "previous" (the last run on the same vehicle)."""
    r, _ = _run(db, c, run_id)
    if against == "previous":
        other = previous_run(db, r)
        if other is None:
            raise HTTPException(404, "no earlier run on this vehicle (same asset or board ID)")
    else:
        try:
            other, _ = _run(db, c, uuid.UUID(against))  # access-checked like any run
        except ValueError:
            raise HTTPException(422, "against must be a run id or 'previous'") from None
    return diff(config_of(r), config_of(other))
