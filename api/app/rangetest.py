"""P2 Range Test: requirements → plans → test points (+limits) → auto checks → sign-off → findings → report.

Roles (CLAUDE.md §2): program lead plans; test engineer closes points + writes findings; members read/comment.
"""

import html
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import checks, pipeline, worker
from .access import _can_write, _deny_external, _program, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import (
    CheckResult,
    Finding,
    FindingComment,
    Limit,
    Program,
    Requirement,
    Run,
    TestPlan,
    TestPoint,
    TestPointRun,
    User,
)
from .pipeline import verdict


def emit(*a, **k):
    from .connections import emit as _e

    return _e(*a, **k)


def enqueue_deliveries(ids):
    from .connections import enqueue_deliveries as _q

    _q(ids)

router = APIRouter()
PLAN_ROLES = {"program_lead"}


def _can_plan(c: Ctx, role: str | None):
    if "org_admin" not in c.roles and role not in PLAN_ROLES:
        raise HTTPException(403, "only program leads can edit requirements and test plans")


def _member(db, c, program_id):
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    return p, role


def _plan(db: Session, c: Ctx, plan_id: uuid.UUID) -> tuple[TestPlan, str | None]:
    plan = db.scalar(select(TestPlan).where(TestPlan.id == plan_id, TestPlan.org_id == c.org.id))
    if plan is None:
        raise HTTPException(404, "test plan not found")
    _, role = _member(db, c, plan.program_id)
    return plan, role


def _point(db: Session, c: Ctx, point_id: uuid.UUID) -> tuple[TestPoint, TestPlan, str | None]:
    tp = db.get(TestPoint, point_id)
    if tp is None:
        raise HTTPException(404, "test point not found")
    plan, role = _plan(db, c, tp.plan_id)
    return tp, plan, role


def _refresh_program(db: Session, program_id: uuid.UUID):
    """Re-run derived channels + checks on every ready run in the program (background jobs)."""
    for rid in db.scalars(select(Run.id).where(Run.program_id == program_id, Run.status == "ready")):
        worker.enqueue(rid, "refresh_run")


# ---------- requirements ----------

class RequirementIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=300)
    text: str = Field("", max_length=20_000)
    category: Literal["essential", "desirable"] = "essential"
    reference: str = Field("", max_length=200)
    target: str = Field("", max_length=300)


@router.get("/programs/{program_id}/requirements")
def list_requirements(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    return [{"id": r.id, "code": r.code, "title": r.title, "text": r.text, "category": r.category,
             "reference": r.reference, "target": r.target}
            for r in db.scalars(select(Requirement).where(Requirement.program_id == p.id).order_by(Requirement.code))]


@router.post("/programs/{program_id}/requirements", status_code=201)
def create_requirement(program_id: uuid.UUID, body: RequirementIn, c: Ctx = Depends(ctx),
                       db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_plan(c, role)
    r = Requirement(org_id=c.org.id, program_id=p.id, **body.model_dump())
    db.add(r)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"requirement {body.code} already exists") from None
    c.audit(db, "requirement.create", "requirement", r.id, code=r.code)
    db.commit()
    return {"id": r.id, "code": r.code, "title": r.title, "text": r.text, "category": r.category,
            "reference": r.reference, "target": r.target}


# ---------- test plans / points / limits ----------

class PlanIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=10_000)


class LimitIn(BaseModel):
    channel: str = Field(min_length=1, max_length=255)
    kind: Literal["min", "max", "range", "rate", "duration"]
    lo: float | None = None
    hi: float | None = None
    window_s: float | None = None


class WindowIn(BaseModel):
    """Evaluate limits only where `channel <op> value`, e.g. vehicle_status.nav_state == 3 (hover)."""
    channel: str = Field(min_length=1, max_length=255)
    op: Literal["==", "!=", ">", ">=", "<", "<="]
    value: float


class PointIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=300)
    conditions: str = Field("", max_length=10_000)
    requirement_id: uuid.UUID | None = None
    scope: Literal["linked", "program"] = "linked"
    window: WindowIn | None = None
    limits: list[LimitIn] = Field(default_factory=list, max_length=50)


class PointPatch(BaseModel):
    scope: Literal["linked", "program"] | None = None
    window: WindowIn | None = None
    clear_window: bool = False


class CloseIn(BaseModel):
    run_id: uuid.UUID
    note: str = Field("", max_length=5000)


def _check_limit(lim: LimitIn):
    if err := checks.validate(lim.kind, lim.lo, lim.hi, lim.window_s):
        raise HTTPException(422, f"{lim.channel}: {err}")


def _window_out(tp: TestPoint):
    return {"channel": tp.window_channel, "op": tp.window_op, "value": tp.window_value} if tp.window_channel else None


def _set_window(tp: TestPoint, w: WindowIn | None):
    tp.window_channel, tp.window_op, tp.window_value = (w.channel, w.op, w.value) if w else (None, None, None)


def _limit_out(lim: Limit):
    return {"id": lim.id, "channel": lim.channel, "kind": lim.kind, "lo": lim.lo, "hi": lim.hi,
            "window_s": lim.window_s}


@router.get("/programs/{program_id}/test-plans")
def list_plans(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    out = []
    for plan in db.scalars(select(TestPlan).where(TestPlan.program_id == p.id).order_by(TestPlan.created_at)):
        statuses = list(db.scalars(select(TestPoint.status).where(TestPoint.plan_id == plan.id)))
        out.append({"id": plan.id, "name": plan.name, "description": plan.description, "points": len(statuses),
                    "closed": statuses.count("closed"), "created_at": plan.created_at})
    return out


@router.get("/programs/{program_id}/test-points")
def list_points(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Every test point in the program (for linking runs at import or from a live session)."""
    p, _ = _member(db, c, program_id)
    rows = db.execute(select(TestPoint, TestPlan.name).join(TestPlan, TestPlan.id == TestPoint.plan_id)
                      .where(TestPlan.program_id == p.id).order_by(TestPlan.name, TestPoint.code)).all()
    return [{"id": tp.id, "code": tp.code, "title": tp.title, "plan": plan, "status": tp.status, "scope": tp.scope}
            for tp, plan in rows]


@router.post("/programs/{program_id}/test-plans", status_code=201)
def create_plan(program_id: uuid.UUID, body: PlanIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_plan(c, role)
    plan = TestPlan(org_id=c.org.id, program_id=p.id, name=body.name, description=body.description,
                    created_by=c.user.id)
    db.add(plan)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "test plan name already exists") from None
    c.audit(db, "testplan.create", "test_plan", plan.id, name=plan.name)
    db.commit()
    return {"id": plan.id, "name": plan.name, "description": plan.description}


def _plan_detail(db: Session, plan: TestPlan) -> dict:
    points = db.scalars(select(TestPoint).where(TestPoint.plan_id == plan.id).order_by(TestPoint.code)).all()
    pids = [tp.id for tp in points]
    limits = db.scalars(select(Limit).where(Limit.test_point_id.in_(pids))).all()
    reqs = {r.id: r for r in db.scalars(select(Requirement).where(Requirement.program_id == plan.program_id))}
    runs = db.scalars(select(Run).where(Run.program_id == plan.program_id, Run.status == "ready")
                      .order_by(Run.created_at.desc()).limit(25)).all()
    results = db.scalars(select(CheckResult).where(CheckResult.test_point_id.in_(pids),
                                                   CheckResult.run_id.in_([r.id for r in runs]))).all()
    names = dict(db.execute(select(User.id, User.name)).all()) if any(tp.closed_by for tp in points) else {}
    by = {}
    for res in results:
        by.setdefault((res.test_point_id, res.run_id), []).append(res.passed)
    links = set(db.execute(select(TestPointRun.test_point_id, TestPointRun.run_id)
                           .where(TestPointRun.test_point_id.in_(pids))).all())
    out_points = []
    for tp in points:
        req = reqs.get(tp.requirement_id)
        verdicts = {str(r.id): verdict(by.get((tp.id, r.id), []))
                    if tp.scope == "program" or (tp.id, r.id) in links else "not_linked" for r in runs}
        out_points.append({
            "id": tp.id, "code": tp.code, "title": tp.title, "conditions": tp.conditions, "status": tp.status,
            "scope": tp.scope, "window": _window_out(tp),
            "linked_runs": [str(rid) for t, rid in links if t == tp.id],
            "requirement": {"id": req.id, "code": req.code, "title": req.title} if req else None,
            "limits": [_limit_out(lim) for lim in limits if lim.test_point_id == tp.id],
            "verdicts": verdicts, "closed_by": names.get(tp.closed_by), "closed_at": tp.closed_at,
            "closure_run_id": tp.closure_run_id, "closure_note": tp.closure_note})
    closed = sum(tp["status"] == "closed" for tp in out_points)
    latest = str(runs[0].id) if runs else None
    return {
        "id": plan.id, "program_id": plan.program_id, "name": plan.name, "description": plan.description,
        "points": out_points, "runs": [{"id": r.id, "name": r.name, "created_at": r.created_at} for r in runs],
        "summary": {"points": len(out_points), "closed": closed,
                    "passing": sum(p["status"] != "closed" and latest and p["verdicts"][latest] == "pass"
                                   for p in out_points),
                    "failing": sum(bool(latest) and p["verdicts"][latest] == "fail" for p in out_points)},
    }


@router.get("/test-plans/{plan_id}")
def get_plan(plan_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    plan, _ = _plan(db, c, plan_id)
    return _plan_detail(db, plan)


@router.post("/test-plans/{plan_id}/test-points", status_code=201)
def create_point(plan_id: uuid.UUID, body: PointIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    plan, role = _plan(db, c, plan_id)
    _can_plan(c, role)
    if body.requirement_id and db.scalar(select(Requirement.id).where(
            Requirement.id == body.requirement_id, Requirement.program_id == plan.program_id)) is None:
        raise HTTPException(404, "requirement not found in this program")
    for lim in body.limits:
        _check_limit(lim)
    tp = TestPoint(plan_id=plan.id, code=body.code, title=body.title, conditions=body.conditions,
                   requirement_id=body.requirement_id, scope=body.scope)
    _set_window(tp, body.window)
    db.add(tp)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"test point {body.code} already exists in this plan") from None
    for lim in body.limits:
        db.add(Limit(test_point_id=tp.id, **lim.model_dump()))
    c.audit(db, "testpoint.create", "test_point", tp.id, code=tp.code, limits=len(body.limits), scope=tp.scope,
            window=_window_out(tp))
    db.commit()
    _refresh_program(db, plan.program_id)
    return {"id": tp.id, "code": tp.code, "scope": tp.scope, "window": _window_out(tp)}


@router.patch("/test-points/{point_id}")
def update_point(point_id: uuid.UUID, body: PointPatch, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Change which runs a test point judges (scope) and where inside them (evaluation window)."""
    tp, plan, role = _point(db, c, point_id)
    _can_plan(c, role)
    before = {"scope": tp.scope, "window": _window_out(tp)}
    if body.scope:
        tp.scope = body.scope
    if body.window or body.clear_window:
        _set_window(tp, body.window)
    c.audit(db, "testpoint.update", "test_point", tp.id, code=tp.code, before=before,
            after={"scope": tp.scope, "window": _window_out(tp)})
    db.commit()
    _refresh_program(db, plan.program_id)
    return {"id": tp.id, "code": tp.code, "scope": tp.scope, "window": _window_out(tp)}


@router.put("/test-points/{point_id}/runs/{run_id}", status_code=204)
def link_run(point_id: uuid.UUID, run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """This run executes this test point: its limits now judge the run."""
    tp, plan, role = _point(db, c, point_id)
    _can_write(c, role)
    if db.scalar(select(Run.id).where(Run.id == run_id, Run.program_id == plan.program_id)) is None:
        raise HTTPException(404, "run not found in this program")
    pipeline.link(db, plan.program_id, run_id, [tp.id], c.user.id)
    c.audit(db, "testpoint.link_run", "test_point", tp.id, code=tp.code, run=str(run_id))
    db.commit()
    worker.enqueue(run_id, "refresh_run")


@router.delete("/test-points/{point_id}/runs/{run_id}", status_code=204)
def unlink_run(point_id: uuid.UUID, run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    tp, plan, role = _point(db, c, point_id)
    _can_write(c, role)
    if tp.closure_run_id == run_id:
        raise HTTPException(409, "this run is the closure evidence; reopen the test point first")
    link = db.get(TestPointRun, (tp.id, run_id))
    if link is None:
        raise HTTPException(404, "run is not linked to this test point")
    db.delete(link)
    c.audit(db, "testpoint.unlink_run", "test_point", tp.id, code=tp.code, run=str(run_id))
    db.commit()
    worker.enqueue(run_id, "refresh_run")


@router.post("/test-points/{point_id}/limits", status_code=201)
def add_limit(point_id: uuid.UUID, body: LimitIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    tp, plan, role = _point(db, c, point_id)
    _can_plan(c, role)
    _check_limit(body)
    lim = Limit(test_point_id=tp.id, **body.model_dump())
    db.add(lim)
    db.flush()
    c.audit(db, "limit.create", "limit", lim.id, test_point=tp.code, **body.model_dump())
    db.commit()
    _refresh_program(db, plan.program_id)
    return _limit_out(lim)


@router.delete("/limits/{limit_id}", status_code=204)
def delete_limit(limit_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    lim = db.get(Limit, limit_id)
    if lim is None:
        raise HTTPException(404, "limit not found")
    tp, plan, role = _point(db, c, lim.test_point_id)
    _can_plan(c, role)
    db.delete(lim)
    c.audit(db, "limit.delete", "limit", limit_id, test_point=tp.code, channel=lim.channel, kind=lim.kind)
    db.commit()


@router.post("/test-plans/{plan_id}/evaluate", status_code=202)
def evaluate_plan(plan_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    plan, role = _plan(db, c, plan_id)
    _can_write(c, role)
    _refresh_program(db, plan.program_id)
    return {"queued": True}


@router.get("/runs/{run_id}/checks")
def run_checks(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    rows = db.execute(select(CheckResult, Limit, TestPoint, TestPlan).join(Limit, Limit.id == CheckResult.limit_id)
                      .join(TestPoint, TestPoint.id == CheckResult.test_point_id)
                      .join(TestPlan, TestPlan.id == TestPoint.plan_id)
                      .where(CheckResult.run_id == r.id).order_by(TestPlan.name, TestPoint.code)).all()
    return [{"id": res.id, "plan": plan.name, "plan_id": plan.id, "test_point": tp.code, "test_point_id": tp.id,
             "test_point_title": tp.title, "limit": _limit_out(lim), "passed": res.passed, "observed": res.observed,
             "detail": res.detail, "t0": res.t0, "t1": res.t1, "evaluated_at": res.evaluated_at}
            for res, lim, tp, plan in rows]


@router.post("/test-points/{point_id}/close")
def close_point(point_id: uuid.UUID, body: CloseIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Sign-off: a test point closes only against a run where every limit passed."""
    tp, plan, role = _point(db, c, point_id)
    _can_write(c, role)
    if tp.status == "closed":
        raise HTTPException(409, "test point already closed")
    run = db.scalar(select(Run).where(Run.id == body.run_id, Run.program_id == plan.program_id))
    if run is None:
        raise HTTPException(404, "run not found in this program")
    results = list(db.scalars(select(CheckResult.passed).where(CheckResult.test_point_id == tp.id,
                                                               CheckResult.run_id == run.id)))
    if (v := verdict(results)) != "pass":
        raise HTTPException(409, f"cannot close: verdict on this run is {v.replace('_', ' ')}")
    tp.status, tp.closed_by, tp.closed_at = "closed", c.user.id, datetime.now(UTC)
    tp.closure_run_id, tp.closure_note = run.id, body.note
    c.audit(db, "testpoint.close", "test_point", tp.id, code=tp.code, run=str(run.id), sha256=run.sha256,
            note=body.note)
    ids = emit(db, plan.program_id, "testpoint.closed", {"test_point": tp.code, "title": tp.title, "plan": plan.name,
                                                         "run_id": str(run.id), "signed_by": c.user.email})
    db.commit()
    enqueue_deliveries(ids)
    return {"id": tp.id, "status": tp.status}


@router.post("/test-points/{point_id}/reopen")
def reopen_point(point_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    tp, _, role = _point(db, c, point_id)
    _can_plan(c, role)
    tp.status, tp.closed_by, tp.closed_at, tp.closure_run_id, tp.closure_note = "open", None, None, None, ""
    c.audit(db, "testpoint.reopen", "test_point", tp.id, code=tp.code)
    db.commit()
    return {"id": tp.id, "status": tp.status}


# ---------- findings ----------

class FindingIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    body: str = Field("", max_length=20_000)
    run_id: uuid.UUID | None = None
    test_point_id: uuid.UUID | None = None
    check_result_id: uuid.UUID | None = None
    t0: float | None = None
    t1: float | None = None


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


def _finding_out(f: Finding, names: dict, extra: dict | None = None):
    return {"id": f.id, "program_id": f.program_id, "run_id": f.run_id, "test_point_id": f.test_point_id,
            "check_result_id": f.check_result_id, "title": f.title, "severity": f.severity, "status": f.status,
            "body": f.body, "t0": f.t0, "t1": f.t1, "created_by": names.get(f.created_by), "created_at": f.created_at,
            "resolved_by": names.get(f.resolved_by), "resolved_at": f.resolved_at, **(extra or {})}


def _names(db):
    return dict(db.execute(select(User.id, User.name)).all())


def _finding(db, c, finding_id) -> tuple[Finding, str | None]:
    f = db.scalar(select(Finding).where(Finding.id == finding_id, Finding.org_id == c.org.id))
    if f is None:
        raise HTTPException(404, "finding not found")
    _, role = _member(db, c, f.program_id)
    return f, role


@router.get("/programs/{program_id}/findings")
def list_findings(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    names = _names(db)
    return [_finding_out(f, names) for f in db.scalars(
        select(Finding).where(Finding.program_id == p.id).order_by(Finding.status, Finding.created_at.desc()))]


@router.post("/programs/{program_id}/findings", status_code=201)
def create_finding(program_id: uuid.UUID, body: FindingIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    if body.run_id and db.scalar(select(Run.id).where(Run.id == body.run_id, Run.program_id == p.id)) is None:
        raise HTTPException(404, "run not found in this program")
    if body.test_point_id and db.scalar(
        select(TestPoint.id)
        .join(TestPlan, TestPlan.id == TestPoint.plan_id)
        .where(TestPoint.id == body.test_point_id, TestPlan.program_id == p.id)
    ) is None:
        raise HTTPException(404, "test point not found in this program")
    if body.check_result_id:
        cr = db.get(CheckResult, body.check_result_id)
        if cr is None or db.scalar(select(Run.program_id).where(Run.id == cr.run_id)) != p.id:
            raise HTTPException(404, "check result not found in this program")
    f = Finding(org_id=c.org.id, program_id=p.id, created_by=c.user.id, **body.model_dump())
    db.add(f)
    db.flush()
    c.audit(db, "finding.create", "finding", f.id, title=f.title, severity=f.severity)
    ids = emit(db, p.id, "finding.created", {"finding_id": str(f.id), "title": f.title, "severity": f.severity,
                                             "run_id": str(f.run_id) if f.run_id else None, "by": c.user.email})
    db.commit()
    enqueue_deliveries(ids)
    return _finding_out(f, _names(db))


@router.get("/findings/{finding_id}")
def get_finding(finding_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    f, _ = _finding(db, c, finding_id)
    names = _names(db)
    comments = db.scalars(select(FindingComment).where(FindingComment.finding_id == f.id)
                          .order_by(FindingComment.created_at))
    return _finding_out(f, names, {"comments": [{"id": cm.id, "author": names.get(cm.user_id), "body": cm.body,
                                                 "created_at": cm.created_at} for cm in comments]})


@router.post("/findings/{finding_id}/comments", status_code=201)
def comment_finding(finding_id: uuid.UUID, body: CommentIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    f, _ = _finding(db, c, finding_id)  # any non-external member may comment (analysts annotate)
    cm = FindingComment(finding_id=f.id, user_id=c.user.id, body=body.body)
    db.add(cm)
    c.audit(db, "finding.comment", "finding", f.id)
    db.commit()
    return {"id": cm.id, "author": c.user.name, "body": cm.body, "created_at": cm.created_at}


@router.post("/findings/{finding_id}/resolve")
def resolve_finding(finding_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    f, role = _finding(db, c, finding_id)
    _can_write(c, role)
    f.status, f.resolved_by, f.resolved_at = "resolved", c.user.id, datetime.now(UTC)
    c.audit(db, "finding.resolve", "finding", f.id)
    db.commit()
    return _finding_out(f, _names(db))


# ---------- report ----------

CSS = """body{font:13px/1.5 Inter,system-ui,sans-serif;color:#111;margin:32px auto;max-width:980px;padding:0 24px}
h1{font-size:22px;margin:0}h2{font-size:15px;margin:28px 0 8px;border-bottom:2px solid #111;padding-bottom:4px}
table{width:100%;border-collapse:collapse;margin:6px 0}
th,td{text-align:left;padding:5px 8px;border-bottom:1px solid #ddd;vertical-align:top}
th{font-size:11px;text-transform:uppercase;color:#555}.mono{font-family:ui-monospace,monospace;font-size:11.5px}
.pass{color:#0a7d2c;font-weight:600}.fail{color:#c81e1e;font-weight:600}.muted{color:#666}.brand b{color:#d70015}
.meta{display:flex;gap:24px;margin:8px 0 0}.box{border:1px solid #ddd;padding:10px 12px;border-radius:6px;margin:8px 0}
@media print{body{margin:0}a{color:inherit;text-decoration:none}}"""


@router.get("/test-plans/{plan_id}/report", response_class=HTMLResponse)
def plan_report(plan_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Self-contained HTML test report; every verdict traces to requirement, limit, run and raw-file SHA-256.
    ponytail: browser 'Print → PDF' for PDF; add server-side PDF when a customer needs signed PDFs."""
    plan, _ = _plan(db, c, plan_id)
    d = _plan_detail(db, plan)
    program = db.get(Program, plan.program_id)
    e = html.escape
    runs = {r.id: r for r in db.scalars(select(Run).where(Run.program_id == plan.program_id))}
    findings = db.scalars(select(Finding).where(Finding.program_id == plan.program_id,
                                                Finding.test_point_id.in_([p["id"] for p in d["points"]]))).all()
    names = _names(db)
    rows, details = [], []
    for p in d["points"]:
        judged = [r["id"] for r in d["runs"] if p["verdicts"][str(r["id"])] != "not_linked"]
        ev_id = p["closure_run_id"] or (judged[0] if judged else None)
        ev = runs.get(ev_id)
        v = "closed" if p["status"] == "closed" else (p["verdicts"].get(str(ev_id), "no_data") if ev else "no_data")
        cls = "pass" if v in ("closed", "pass") else "fail" if v == "fail" else "muted"
        req = p["requirement"]
        rows.append(f"<tr><td class=mono>{e(req['code']) if req else '—'}</td><td class=mono>{e(p['code'])}</td>"
                    f"<td>{e(p['title'])}</td><td class={cls}>{e(v.replace('_', ' ').upper())}</td>"
                    f"<td>{e(ev.name) if ev else '—'}</td></tr>")
        res = {r.limit_id: r for r in db.scalars(select(CheckResult).where(
            CheckResult.test_point_id == p["id"], CheckResult.run_id == ev_id))} if ev else {}
        lim_rows = "".join(
            f"<tr><td class=mono>{e(lim['channel'])}</td><td>{e(lim['kind'])}</td>"
            f"<td class=mono>{_spec(lim)}</td>"
            f"<td class=mono>{e(res[lim['id']].detail) if lim['id'] in res else '—'}</td>"
            f"<td class={_cls(res.get(lim['id']))}>{_word(res.get(lim['id']))}</td></tr>" for lim in p["limits"])
        note = f" · {e(p['closure_note'])}" if p["closure_note"] else ""
        signoff = (f"<p>Closed by <b>{e(p['closed_by'] or '')}</b> on {p['closed_at']:%Y-%m-%d %H:%M} UTC{note}</p>"
                   if p["status"] == "closed" else "")
        src = (f"<p class='muted mono'>Evidence: {e(ev.filename)} · sha256 {ev.sha256} · run {ev.id}</p>"
               if ev else "<p class=muted>No evidence run yet.</p>")
        details.append(f"<div class=box><b class=mono>{e(p['code'])}</b> {e(p['title'])}"
                       f"{'<p class=muted>Conditions: ' + e(p['conditions']) + '</p>' if p['conditions'] else ''}"
                       f"<p class=muted>Judges: {'every run' if p['scope'] == 'program' else 'linked runs'}"
                       f"{_window_text(p['window'])}</p>"
                       f"<table><tr><th>Channel</th><th>Check</th><th>Limit</th><th>Observed</th><th>Result</th></tr>"
                       f"{lim_rows}</table>{signoff}{src}</div>")
    frows = "".join(f"<tr><td>{e(f.severity)}</td><td>{e(f.title)}</td><td>{e(f.status)}</td>"
                    f"<td>{e(names.get(f.created_by) or '')}</td></tr>" for f in findings) or \
        "<tr><td colspan=4 class=muted>None</td></tr>"
    s = d["summary"]
    c.audit(db, "report.generate", "test_plan", plan.id)
    db.commit()
    return f"""<!doctype html><html><head><meta charset=utf-8><title>{e(plan.name)} — test report</title>
<style>{CSS}</style></head><body>
<div class=brand><b>RED</b>line · Test Report</div><h1>{e(plan.name)}</h1>
<div class="meta muted"><span>Program: {e(program.name)}</span><span>Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC
by {e(c.user.name or c.user.email)}</span></div>
{'<p>' + e(plan.description) + '</p>' if plan.description else ''}
<h2>Summary</h2><p>{s['points']} test points · <b class=pass>{s['closed']} closed</b> · {s['passing']} passing (open)
· <b class=fail>{s['failing']} failing</b></p>
<h2>Requirements traceability</h2><table><tr><th>Requirement</th><th>Test point</th><th>Title</th><th>Status</th>
<th>Evidence run</th></tr>{''.join(rows)}</table>
<h2>Test point results</h2>{''.join(details)}
<h2>Findings</h2><table><tr><th>Severity</th><th>Title</th><th>Status</th><th>Raised by</th></tr>{frows}</table>
<p class=muted>Every result above is computed from immutable raw files (SHA-256 shown)
over all samples, not downsampled.</p></body></html>"""


def _window_text(w):
    return f" · only where {html.escape(w['channel'])} {html.escape(w['op'])} {w['value']:g}" if w else ""


def _spec(lim):
    k, lo, hi, w = lim["kind"], lim["lo"], lim["hi"], lim["window_s"]
    if k == "min":
        return f"≥ {lo:g}"
    if k == "max":
        return f"≤ {hi:g}"
    if k == "range":
        return f"{lo:g} … {hi:g}"
    if k == "rate":
        return f"|dv/dt| ≤ {hi:g}/s"
    what = f"> {hi:g}" if lo is None else f"< {lo:g}" if hi is None else f"outside {lo:g} … {hi:g}"
    return f"{what} for ≤ {w:g} s"


def _cls(r):
    return "muted" if r is None or r.passed is None else "pass" if r.passed else "fail"


def _word(r):
    return "—" if r is None else "NO DATA" if r.passed is None else "PASS" if r.passed else "FAIL"
