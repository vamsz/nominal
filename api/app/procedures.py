"""Procedures: step-by-step test execution. Each step's start/end/result is stamped onto the run's own timeline,
so steps appear as bands on every plot, as STEP events, and as time windows anyone can jump to.

Live feed: times come from the server clock (live runs use UTC epoch ns). Recorded run: the engineer marks the time
(t_s from run start, e.g. the plot cursor), for post-test annotation of logs.
"""

import time
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import defense, live
from .access import _can_write, _deny_external, _program, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Execution, Procedure, Run

router = APIRouter()


class StepIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    expected: str = Field("", max_length=1000)


class ProcedureIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)
    steps: list[StepIn] = Field(min_length=1, max_length=100)


class StepAction(BaseModel):
    t_s: float | None = Field(None, ge=0, description="seconds from run start; omit on a live feed = now")
    result: Literal["pass", "fail", "skip"] | None = None
    note: str = Field("", max_length=2000)


def _proc_out(p: Procedure) -> dict:
    return {"id": p.id, "program_id": p.program_id, "name": p.name, "description": p.description, "steps": p.steps,
            "created_at": p.created_at}


def _exec_out(e: Execution, run: Run, proc_name: str) -> dict:
    def rel(ns):
        return None if ns is None or run.t_start_ns is None else (ns - run.t_start_ns) / 1e9

    return {"id": e.id, "procedure_id": e.procedure_id, "procedure": proc_name, "run_id": e.run_id, "status": e.status,
            "started_at": e.started_at, "finished_at": e.finished_at,
            "run_t_start": run.t_start_ns / 1e9 if run.t_start_ns else None,
            "steps": [{**{k: s.get(k) for k in ("title", "expected", "result", "note", "by")},
                       "t0": rel(s.get("t_start_ns")), "t1": rel(s.get("t_end_ns")),
                       "t0_epoch": s["t_start_ns"] / 1e9 if s.get("t_start_ns") else None,
                       "t1_epoch": s["t_end_ns"] / 1e9 if s.get("t_end_ns") else None} for s in e.steps]}


def _stamp(run: Run, t_s: float | None) -> int:
    if t_s is not None:
        if run.t_start_ns is None:
            raise HTTPException(409, "run has no data yet")
        return run.t_start_ns + int(t_s * 1e9)
    if run.status == "live":
        return time.time_ns()
    raise HTTPException(422, "recorded run: give t_s (seconds from run start, e.g. the plot cursor)")


def _event(db: Session, run: Run, t_ns: int, text: str):
    if run.status == "live":
        live.push(db, run, {}, [{"t_ns": t_ns, "level": "STEP", "text": text}])  # stored + fanned out to watchers
    else:
        meta = dict(run.meta or {})
        meta["events"] = sorted(meta.get("events", []) + [{"t_ns": t_ns, "level": "STEP", "text": text}],
                                key=lambda e: e["t_ns"])[-500:]
        run.meta = meta


@router.get("/programs/{program_id}/procedures")
def list_procedures(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    return [_proc_out(x) for x in db.scalars(select(Procedure).where(Procedure.program_id == p.id)
                                             .order_by(Procedure.name))]


@router.post("/programs/{program_id}/procedures", status_code=201)
def create_procedure(program_id: uuid.UUID, body: ProcedureIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    proc = Procedure(org_id=c.org.id, program_id=p.id, name=body.name, description=body.description,
                     steps=[s.model_dump() for s in body.steps], created_by=c.user.id)
    db.add(proc)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "a procedure with this name exists in the program") from None
    c.audit(db, "procedure.create", "procedure", proc.id, program=str(p.id), steps=len(body.steps))
    db.commit()
    return _proc_out(proc)


@router.get("/runs/{run_id}/executions")
def list_executions(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    rows = db.execute(select(Execution, Procedure.name).join(Procedure, Procedure.id == Execution.procedure_id)
                      .where(Execution.run_id == r.id).order_by(Execution.started_at)).all()
    return [_exec_out(e, r, n) for e, n in rows]


class ExecIn(BaseModel):
    procedure_id: uuid.UUID
    override_expired: bool = False


@router.post("/runs/{run_id}/executions", status_code=201)
def start_execution(run_id: uuid.UUID, body: ExecIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    proc = db.scalar(select(Procedure).where(Procedure.id == body.procedure_id, Procedure.program_id == r.program_id))
    if proc is None:
        raise HTTPException(404, "procedure not found in this run's program")
    expired = defense.expired_certs_for_run(db, r)
    if expired:
        if not body.override_expired:
            certs = ", ".join(f"{x.sensor_name} ({x.cert_number})" for x in expired)
            raise HTTPException(409, f"expired sensor calibration(s): {certs}")
        if "org_admin" not in c.roles and role != "program_lead":
            raise HTTPException(403, "only org_admin or program_lead can override expired calibrations")
    e = Execution(procedure_id=proc.id, run_id=r.id, started_by=c.user.id,
                  steps=[{**s, "t_start_ns": None, "t_end_ns": None, "result": None, "note": "", "by": None}
                         for s in proc.steps])
    db.add(e)
    db.flush()
    if expired:
        c.audit(db, "calibration.override", "execution", e.id, run=str(r.id),
                certs=[x.cert_number for x in expired])
    c.audit(db, "procedure.start", "execution", e.id, procedure=proc.name, run=str(r.id))
    db.commit()
    return _exec_out(e, r, proc.name)


def _load(db: Session, c: Ctx, execution_id: uuid.UUID) -> tuple[Execution, Run, str]:
    row = db.execute(select(Execution, Procedure.name).join(Procedure, Procedure.id == Execution.procedure_id)
                     .where(Execution.id == execution_id)).first()
    if row is None:
        raise HTTPException(404, "execution not found")
    e, name = row
    r, role = _run(db, c, e.run_id)  # org + program membership
    _can_write(c, role)
    if e.status != "running":
        raise HTTPException(409, f"execution is {e.status}")
    return e, r, name


@router.post("/executions/{execution_id}/steps/{idx}/start")
def start_step(execution_id: uuid.UUID, idx: int, body: StepAction, c: Ctx = Depends(ctx),
               db: Session = Depends(get_db)):
    e, r, name = _load(db, c, execution_id)
    if not 0 <= idx < len(e.steps):
        raise HTTPException(404, "no such step")
    if e.steps[idx]["t_start_ns"] is not None:
        raise HTTPException(409, "step already started")
    t = _stamp(r, body.t_s)
    steps = [dict(s) for s in e.steps]
    steps[idx].update(t_start_ns=t, by=c.user.email)
    e.steps = steps
    _event(db, r, t, f"{name} · step {idx + 1} started: {steps[idx]['title']}")
    c.audit(db, "procedure.step_start", "execution", e.id, step=idx + 1)
    db.commit()
    return _exec_out(e, r, name)


@router.post("/executions/{execution_id}/steps/{idx}/finish")
def finish_step(execution_id: uuid.UUID, idx: int, body: StepAction, c: Ctx = Depends(ctx),
                db: Session = Depends(get_db)):
    e, r, name = _load(db, c, execution_id)
    if not 0 <= idx < len(e.steps):
        raise HTTPException(404, "no such step")
    s = e.steps[idx]
    if s["t_start_ns"] is None or s["t_end_ns"] is not None:
        raise HTTPException(409, "step is not in progress")
    if body.result is None:
        raise HTTPException(422, "result is required: pass, fail or skip")
    t = _stamp(r, body.t_s)
    if t < s["t_start_ns"]:
        raise HTTPException(422, "step cannot end before it started")
    steps = [dict(x) for x in e.steps]
    steps[idx].update(t_end_ns=t, result=body.result, note=body.note, by=c.user.email)
    e.steps = steps
    note = f" ({body.note})" if body.note else ""
    _event(db, r, t, f"{name} · step {idx + 1} {body.result.upper()}: {s['title']}{note}")
    c.audit(db, "procedure.step_finish", "execution", e.id, step=idx + 1, result=body.result)
    db.commit()
    return _exec_out(e, r, name)


class FinishIn(BaseModel):
    status: Literal["done", "aborted"] = "done"


@router.post("/executions/{execution_id}/finish")
def finish_execution(execution_id: uuid.UUID, body: FinishIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    e, r, name = _load(db, c, execution_id)
    if body.status == "done" and any(s["result"] is None for s in e.steps):
        raise HTTPException(409, "every step needs a result before the procedure is done (or abort it)")
    e.status, e.finished_at = body.status, datetime.now(UTC)
    c.audit(db, f"procedure.{body.status}", "execution", e.id,
            results={x: sum(s["result"] == x for s in e.steps) for x in ("pass", "fail", "skip")})
    db.commit()
    return _exec_out(e, r, name)
