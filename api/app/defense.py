"""Defense Apps: Flight Test Cards, FRACAS, Calibration Manager, HIL Bench Manager."""

import fnmatch
import html
import uuid
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import pipeline, storage
from .access import _can_write, _deny_external, _program, _readable_programs, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import (
    Asset,
    CalibrationCert,
    Channel,
    CheckResult,
    Finding,
    FlightTestCard,
    FracasReport,
    HilBench,
    HilBooking,
    Run,
    TestPlan,
    TestPoint,
    TestPointRun,
    User,
)
from .pipeline import verdict

router = APIRouter()

CARD_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"briefed"},
    "briefed": {"active"},
    "active": {"debriefed"},
    "debriefed": {"closed"},
    "closed": set(),
}

FRACAS_TRANSITIONS: dict[str, set[str]] = {
    "open": {"root_cause"},
    "root_cause": {"corrective_action"},
    "corrective_action": {"retest", "closed"},
    "retest": {"closed", "corrective_action"},
    "closed": set(),
}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _member(db: Session, c: Ctx, program_id: uuid.UUID):
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    return p, role


def _check_asset(db: Session, org_id: uuid.UUID, asset_id: uuid.UUID | None):
    if asset_id is not None and db.scalar(select(Asset.id).where(Asset.id == asset_id, Asset.org_id == org_id)) is None:
        raise HTTPException(404, "asset not found")


def _check_run(db: Session, org_id: uuid.UUID, program_id: uuid.UUID, run_id: uuid.UUID | None) -> Run | None:
    if run_id is None:
        return None
    r = db.scalar(select(Run).where(Run.id == run_id, Run.org_id == org_id, Run.program_id == program_id))
    if r is None:
        raise HTTPException(404, "run not found in this program")
    return r


# =====================================================================
# 1. Flight Test Cards
# =====================================================================


class PreflightItemIn(BaseModel):
    item: str = Field(min_length=1, max_length=300)
    checked: bool = False


class CardPointIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    condition: str = Field("", max_length=500)
    target: str = Field("", max_length=500)
    limit_text: str = Field("", max_length=500)
    abort_rule: str = Field("", max_length=500)
    status: Literal["pending", "pass", "fail", "aborted"] = "pending"


class CardIn(BaseModel):
    card_number: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=300)
    asset_id: uuid.UUID | None = None
    plan_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    pilot: str = Field("", max_length=200)
    conductor: str = Field("", max_length=200)
    weather_limits: str = Field("", max_length=2000)
    abort_criteria: str = Field("", max_length=5000)
    preflight_items: list[PreflightItemIn] = Field(default_factory=list, max_length=100)
    points: list[CardPointIn] = Field(default_factory=list, max_length=200)


class CardPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    asset_id: uuid.UUID | None = None
    plan_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    pilot: str | None = Field(None, max_length=200)
    conductor: str | None = Field(None, max_length=200)
    weather_limits: str | None = Field(None, max_length=2000)
    abort_criteria: str | None = Field(None, max_length=5000)
    preflight_items: list[PreflightItemIn] | None = Field(None, max_length=100)
    points: list[CardPointIn] | None = Field(None, max_length=200)


class CardTransitionIn(BaseModel):
    status: Literal["draft", "briefed", "active", "debriefed", "closed"]


class SyncChecksIn(BaseModel):
    run_id: uuid.UUID | None = None


def _card_out(card: FlightTestCard) -> dict:
    return {
        "id": card.id,
        "program_id": card.program_id,
        "card_number": card.card_number,
        "title": card.title,
        "asset_id": card.asset_id,
        "plan_id": card.plan_id,
        "run_id": card.run_id,
        "pilot": card.pilot,
        "conductor": card.conductor,
        "weather_limits": card.weather_limits,
        "abort_criteria": card.abort_criteria,
        "preflight_items": card.preflight_items or [],
        "points": card.points or [],
        "status": card.status,
        "created_at": card.created_at,
        "updated_at": card.updated_at,
    }


def _load_card(db: Session, c: Ctx, card_id: uuid.UUID) -> tuple[FlightTestCard, str | None]:
    card = db.scalar(select(FlightTestCard).where(FlightTestCard.id == card_id, FlightTestCard.org_id == c.org.id))
    if card is None:
        raise HTTPException(404, "flight test card not found")
    _, role = _member(db, c, card.program_id)
    return card, role


@router.get("/programs/{program_id}/test-cards")
def list_test_cards(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    rows = db.scalars(
        select(FlightTestCard).where(FlightTestCard.program_id == p.id).order_by(FlightTestCard.created_at.desc())
    )
    return [_card_out(x) for x in rows]


@router.post("/programs/{program_id}/test-cards", status_code=201)
def create_test_card(program_id: uuid.UUID, body: CardIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    _check_asset(db, c.org.id, body.asset_id)
    _check_run(db, c.org.id, p.id, body.run_id)
    if (
        body.plan_id is not None
        and db.scalar(select(TestPlan.id).where(TestPlan.id == body.plan_id, TestPlan.program_id == p.id)) is None
    ):
        raise HTTPException(404, "test plan not found in this program")

    pts = [pt.model_dump() for pt in body.points]
    if not pts and body.plan_id is not None:
        tps = db.scalars(select(TestPoint).where(TestPoint.plan_id == body.plan_id).order_by(TestPoint.code)).all()
        pts = [
            {
                "code": tp.code,
                "condition": tp.conditions,
                "target": tp.title,
                "limit_text": "",
                "abort_rule": "",
                "status": "pass" if tp.status == "closed" else "pending",
            }
            for tp in tps
        ]

    card = FlightTestCard(
        org_id=c.org.id,
        program_id=p.id,
        card_number=body.card_number,
        title=body.title,
        asset_id=body.asset_id,
        plan_id=body.plan_id,
        run_id=body.run_id,
        pilot=body.pilot,
        conductor=body.conductor,
        weather_limits=body.weather_limits,
        abort_criteria=body.abort_criteria,
        preflight_items=[x.model_dump() for x in body.preflight_items],
        points=pts,
        created_by=c.user.id,
    )
    db.add(card)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"test card {body.card_number} already exists") from None
    c.audit(db, "test_card.create", "flight_test_card", card.id, card_number=card.card_number)
    db.commit()
    return _card_out(card)


@router.get("/test-cards/{card_id}")
def get_test_card(card_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    card, _ = _load_card(db, c, card_id)
    return _card_out(card)


@router.patch("/test-cards/{card_id}")
def patch_test_card(card_id: uuid.UUID, body: CardPatch, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    card, role = _load_card(db, c, card_id)
    _can_write(c, role)
    ch = body.model_dump(exclude_unset=True)
    if "asset_id" in ch:
        _check_asset(db, c.org.id, ch["asset_id"])
    if "run_id" in ch:
        _check_run(db, c.org.id, card.program_id, ch["run_id"])
    if (
        ch.get("plan_id") is not None
        and db.scalar(select(TestPlan.id).where(TestPlan.id == ch["plan_id"], TestPlan.program_id == card.program_id))
        is None
    ):
        raise HTTPException(404, "test plan not found in this program")
    for k, v in ch.items():
        setattr(card, k, v)
    card.updated_at = datetime.now(UTC)
    c.audit(db, "test_card.update", "flight_test_card", card.id, fields=sorted(ch))
    db.commit()
    return _card_out(card)


@router.post("/test-cards/{card_id}/transition")
def transition_test_card(
    card_id: uuid.UUID, body: CardTransitionIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)
):
    card, role = _load_card(db, c, card_id)
    _can_write(c, role)
    allowed = CARD_TRANSITIONS.get(card.status, set())
    if body.status not in allowed:
        raise HTTPException(409, f"cannot transition test card from {card.status} to {body.status}")
    prev = card.status
    card.status = body.status
    card.updated_at = datetime.now(UTC)
    c.audit(db, "test_card.transition", "flight_test_card", card.id, from_status=prev, to_status=body.status)
    db.commit()
    return _card_out(card)


@router.post("/test-cards/{card_id}/sync-checks")
def sync_test_card_checks(
    card_id: uuid.UUID, body: SyncChecksIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)
):
    card, role = _load_card(db, c, card_id)
    _can_write(c, role)
    run_id = body.run_id or card.run_id
    if run_id is None:
        raise HTTPException(409, "link a run first or pass run_id")
    run = _check_run(db, c.org.id, card.program_id, run_id)
    assert run is not None
    card.run_id = run.id

    tp_query = (
        select(TestPoint)
        .join(TestPlan, TestPlan.id == TestPoint.plan_id)
        .where(TestPlan.program_id == card.program_id)
    )
    if card.plan_id is not None:
        tp_query = tp_query.where(TestPoint.plan_id == card.plan_id)
    tps = {tp.code: tp for tp in db.scalars(tp_query)}
    # the card's points are what this sortie executed: link them so their limits judge the run
    on_card = [tps[p["code"]].id for p in card.points or [] if p.get("code") in tps]
    have = set(db.scalars(select(TestPointRun.test_point_id).where(TestPointRun.run_id == run.id)))
    if set(on_card) - have:
        pipeline.link(db, card.program_id, run.id, on_card, c.user.id)
        pipeline.refresh(db, run)

    results_by_tp: dict[uuid.UUID, list[bool | None]] = {}
    if tps:
        tp_ids = [t.id for t in tps.values()]
        for cr in db.scalars(
            select(CheckResult).where(CheckResult.run_id == run.id, CheckResult.test_point_id.in_(tp_ids))
        ):
            results_by_tp.setdefault(cr.test_point_id, []).append(cr.passed)

    updated = []
    for pt in card.points or []:
        p = dict(pt)
        tp = tps.get(p.get("code", ""))
        if tp is not None and tp.id in results_by_tp:
            v = verdict(results_by_tp[tp.id])
            if v == "pass":
                p["status"] = "pass"
            elif v == "fail":
                p["status"] = "fail"
        updated.append(p)
    card.points = updated
    card.updated_at = datetime.now(UTC)
    c.audit(db, "test_card.sync_checks", "flight_test_card", card.id, run_id=str(run.id))
    db.commit()
    return _card_out(card)


@router.get("/test-cards/{card_id}/print.html", response_class=HTMLResponse)
def print_test_card(card_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    card, _ = _load_card(db, c, card_id)
    e = html.escape
    asset = db.get(Asset, card.asset_id) if card.asset_id else None
    run = db.get(Run, card.run_id) if card.run_id else None
    pre_rows = "".join(
        f"<li>{'&#9745;' if x.get('checked') else '&#9744;'} {e(str(x.get('item', '')))}</li>"
        for x in (card.preflight_items or [])
    ) or "<li>None</li>"
    pt_rows = "".join(
        f"<tr><td class=mono>{e(str(p.get('code', '')))}</td><td>{e(str(p.get('condition', '')))}</td>"
        f"<td>{e(str(p.get('target', '')))}</td><td class=mono>{e(str(p.get('limit_text', '')))}</td>"
        f"<td>{e(str(p.get('abort_rule', '')))}</td><td><b>{e(str(p.get('status', 'pending')).upper())}</b></td></tr>"
        for p in (card.points or [])
    ) or "<tr><td colspan=6>No test points</td></tr>"
    c.audit(db, "test_card.print", "flight_test_card", card.id)
    db.commit()
    return f"""<!doctype html><meta charset=utf-8><title>{e(card.card_number)} · {e(card.title)}</title>
<style>body{{font:12px system-ui,sans-serif;margin:24px;color:#111}}
table{{border-collapse:collapse;width:100%;margin-top:12px}}
td,th{{border:1px solid #999;padding:6px;text-align:left;vertical-align:top}}th{{background:#eee}}
.mono{{font:11px ui-monospace,monospace}}.box{{border:1px solid #bbb;padding:10px;margin:10px 0}}
ul{{margin:6px 0;padding-left:18px;list-style:none}}</style>
<h1>Sortie Test Card: {e(card.card_number)} — {e(card.title)}</h1>
<p><b>Status:</b> {e(card.status.upper())} · <b>Pilot:</b> {e(card.pilot or '—')} ·
<b>Conductor:</b> {e(card.conductor or '—')} · <b>Asset:</b> {e(asset.name if asset else '—')}</p>
<div class=box><b>Weather Limits:</b> {e(card.weather_limits or '—')}<br>
<b>Abort Criteria:</b> {e(card.abort_criteria or '—')}</div>
<div class=box><b>Preflight Checklist</b><ul>{pre_rows}</ul></div>
<table><tr><th>Code</th><th>Condition</th><th>Target</th>
<th>Limits</th><th>Abort Rule</th><th>Status</th></tr>{pt_rows}</table>
<p class=mono>Linked Run: {e(run.name) if run else '—'}{f' · sha256 {run.sha256}' if run else ''}</p>"""


# =====================================================================
# 2. FRACAS
# =====================================================================


class FracasIn(BaseModel):
    code: str = Field("", max_length=40)
    title: str = Field(min_length=1, max_length=300)
    severity: Literal["critical", "major", "minor"] = "major"
    asset_id: uuid.UUID | None = None
    failure_run_id: uuid.UUID | None = None
    retest_run_id: uuid.UUID | None = None
    finding_id: uuid.UUID | None = None
    test_point_id: uuid.UUID | None = None
    t0_s: float | None = None
    t1_s: float | None = None
    failure_mode: str = Field("", max_length=5000)
    root_cause: str = Field("", max_length=10000)
    corrective_action: str = Field("", max_length=10000)
    waiver_reason: str = Field("", max_length=5000)
    owner: str = Field("", max_length=320)


class FracasPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    severity: Literal["critical", "major", "minor"] | None = None
    asset_id: uuid.UUID | None = None
    failure_run_id: uuid.UUID | None = None
    retest_run_id: uuid.UUID | None = None
    finding_id: uuid.UUID | None = None
    test_point_id: uuid.UUID | None = None
    t0_s: float | None = None
    t1_s: float | None = None
    failure_mode: str | None = Field(None, max_length=5000)
    root_cause: str | None = Field(None, max_length=10000)
    corrective_action: str | None = Field(None, max_length=10000)
    waiver_reason: str | None = Field(None, max_length=5000)
    owner: str | None = Field(None, max_length=320)


class FracasTransitionIn(BaseModel):
    status: Literal["open", "root_cause", "corrective_action", "retest", "closed"]
    failure_mode: str | None = Field(None, max_length=5000)
    root_cause: str | None = Field(None, max_length=10000)
    corrective_action: str | None = Field(None, max_length=10000)
    retest_run_id: uuid.UUID | None = None
    waiver_reason: str | None = Field(None, max_length=5000)
    owner: str | None = Field(None, max_length=320)


def _fracas_out(r: FracasReport, users: dict[uuid.UUID, str] | None = None) -> dict:
    return {
        "id": r.id,
        "program_id": r.program_id,
        "code": r.code,
        "title": r.title,
        "severity": r.severity,
        "status": r.status,
        "asset_id": r.asset_id,
        "failure_run_id": r.failure_run_id,
        "retest_run_id": r.retest_run_id,
        "finding_id": r.finding_id,
        "test_point_id": r.test_point_id,
        "t0_s": r.t0_s,
        "t1_s": r.t1_s,
        "failure_mode": r.failure_mode,
        "root_cause": r.root_cause,
        "corrective_action": r.corrective_action,
        "waiver_reason": r.waiver_reason,
        "owner": r.owner,
        "closed_by": users.get(r.closed_by) if users and r.closed_by else r.closed_by,
        "closed_at": r.closed_at,
        "created_at": r.created_at,
        "updated_at": r.updated_at,
    }


def _check_fracas_links(db: Session, org_id: uuid.UUID, program_id: uuid.UUID, data: dict):
    if "asset_id" in data:
        _check_asset(db, org_id, data["asset_id"])
    if "failure_run_id" in data:
        _check_run(db, org_id, program_id, data["failure_run_id"])
    if "retest_run_id" in data:
        _check_run(db, org_id, program_id, data["retest_run_id"])
    if data.get("finding_id") is not None:
        fid = db.scalar(
            select(Finding.id).where(Finding.id == data["finding_id"], Finding.program_id == program_id)
        )
        if fid is None:
            raise HTTPException(404, "finding not found in this program")
    if data.get("test_point_id") is not None:
        tp = db.scalar(
            select(TestPoint.id)
            .join(TestPlan, TestPlan.id == TestPoint.plan_id)
            .where(TestPoint.id == data["test_point_id"], TestPlan.program_id == program_id)
        )
        if tp is None:
            raise HTTPException(404, "test point not found in this program")


def _load_fracas(db: Session, c: Ctx, fracas_id: uuid.UUID) -> tuple[FracasReport, str | None]:
    f = db.scalar(select(FracasReport).where(FracasReport.id == fracas_id, FracasReport.org_id == c.org.id))
    if f is None:
        raise HTTPException(404, "FRACAS report not found")
    _, role = _member(db, c, f.program_id)
    return f, role


@router.get("/programs/{program_id}/fracas")
def list_fracas(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    rows = db.scalars(
        select(FracasReport).where(FracasReport.program_id == p.id).order_by(FracasReport.created_at.desc())
    ).all()
    users = dict(db.execute(select(User.id, User.email).where(User.org_id == c.org.id)).all()) if rows else {}
    return [_fracas_out(x, users) for x in rows]


@router.post("/programs/{program_id}/fracas", status_code=201)
def create_fracas(program_id: uuid.UUID, body: FracasIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    data = body.model_dump()
    _check_fracas_links(db, c.org.id, p.id, data)
    code = data.pop("code").strip()
    if not code:
        existing = db.scalars(select(FracasReport.code).where(FracasReport.program_id == p.id)).all()
        n = 1
        while f"FRACAS-{n:03d}" in existing:
            n += 1
        code = f"FRACAS-{n:03d}"
    r = FracasReport(org_id=c.org.id, program_id=p.id, code=code, created_by=c.user.id, **data)
    db.add(r)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"FRACAS code {code} already exists") from None
    c.audit(db, "fracas.create", "fracas_report", r.id, code=r.code, severity=r.severity)
    db.commit()
    return _fracas_out(r)


@router.get("/fracas/{fracas_id}")
def get_fracas(fracas_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _load_fracas(db, c, fracas_id)
    users = dict(db.execute(select(User.id, User.email).where(User.id == r.closed_by)).all()) if r.closed_by else {}
    return _fracas_out(r, users)


@router.patch("/fracas/{fracas_id}")
def patch_fracas(fracas_id: uuid.UUID, body: FracasPatch, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _load_fracas(db, c, fracas_id)
    _can_write(c, role)
    ch = body.model_dump(exclude_unset=True)
    _check_fracas_links(db, c.org.id, r.program_id, ch)
    for k, v in ch.items():
        setattr(r, k, v)
    r.updated_at = datetime.now(UTC)
    c.audit(db, "fracas.update", "fracas_report", r.id, fields=sorted(ch))
    db.commit()
    return _fracas_out(r)


@router.post("/fracas/{fracas_id}/transition")
def transition_fracas(
    fracas_id: uuid.UUID, body: FracasTransitionIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)
):
    r, role = _load_fracas(db, c, fracas_id)
    _can_write(c, role)
    if body.status not in FRACAS_TRANSITIONS.get(r.status, set()):
        raise HTTPException(409, f"cannot transition FRACAS from {r.status} to {body.status}")

    updates = body.model_dump(exclude_unset=True, exclude={"status"})
    _check_fracas_links(db, c.org.id, r.program_id, updates)
    for k, v in updates.items():
        if v is not None:
            setattr(r, k, v)

    if body.status in ("corrective_action", "retest", "closed") and not (r.root_cause or "").strip():
        raise HTTPException(409, "root_cause is required before advancing past root_cause")
    if body.status in ("retest", "closed") and not (r.corrective_action or "").strip():
        raise HTTPException(409, "corrective_action is required before retest or closure")

    if body.status == "closed":
        has_waiver = bool((r.waiver_reason or "").strip())
        if r.retest_run_id is not None:
            retest = _check_run(db, c.org.id, r.program_id, r.retest_run_id)
            assert retest is not None
            if retest.status != "ready":
                raise HTTPException(409, f"retest run must be ready (currently {retest.status})")
        elif not has_waiver:
            raise HTTPException(409, "closing FRACAS requires a ready retest_run_id or an explicit waiver_reason")
        r.closed_by = c.user.id
        r.closed_at = datetime.now(UTC)

    prev = r.status
    r.status = body.status
    r.updated_at = datetime.now(UTC)
    c.audit(
        db,
        "fracas.close" if body.status == "closed" else "fracas.transition",
        "fracas_report",
        r.id,
        code=r.code,
        from_status=prev,
        to_status=body.status,
        retest_run_id=str(r.retest_run_id) if r.retest_run_id else None,
        waiver_reason=r.waiver_reason or None,
    )
    db.commit()
    users = {c.user.id: c.user.email} if r.closed_by == c.user.id else {}
    return _fracas_out(r, users)


@router.get("/fracas/{fracas_id}/report.html", response_class=HTMLResponse)
def fracas_report_html(fracas_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _load_fracas(db, c, fracas_id)
    e = html.escape
    asset = db.get(Asset, r.asset_id) if r.asset_id else None
    frun = db.get(Run, r.failure_run_id) if r.failure_run_id else None
    rrun = db.get(Run, r.retest_run_id) if r.retest_run_id else None
    closer = db.get(User, r.closed_by) if r.closed_by else None
    c.audit(db, "fracas.report", "fracas_report", r.id)
    db.commit()
    fail_sha = f" · sha256 {frun.sha256}" if frun else ""
    fail_win = f" · window {r.t0_s}–{r.t1_s} s" if r.t0_s is not None else ""
    retest_sha = f" · sha256 {rrun.sha256}" if rrun else ""
    closed_ts = f" at {r.closed_at.isoformat()}" if r.closed_at else ""
    return f"""<!doctype html><meta charset=utf-8><title>{e(r.code)} · {e(r.title)}</title>
<style>body{{font:12px system-ui,sans-serif;margin:24px;color:#111}}
table{{border-collapse:collapse;width:100%;margin-top:12px}}
td,th{{border:1px solid #bbb;padding:8px;text-align:left;vertical-align:top}}th{{background:#eee;width:180px}}
.mono{{font:11px ui-monospace,monospace}}</style>
<h1>FRACAS Report: {e(r.code)} — {e(r.title)}</h1>
<p><b>Severity:</b> {e(r.severity.upper())} · <b>Status:</b> {e(r.status.upper())} ·
<b>Owner:</b> {e(r.owner or '—')} · <b>Asset:</b> {e(asset.name if asset else '—')}</p>
<table>
<tr><th>Failure Mode</th><td>{e(r.failure_mode or '—')}</td></tr>
<tr><th>Failure Evidence</th><td class=mono>{e(frun.name) if frun else '—'}{fail_sha}{fail_win}</td></tr>
<tr><th>Root Cause</th><td>{e(r.root_cause or '—')}</td></tr>
<tr><th>Corrective Action</th><td>{e(r.corrective_action or '—')}</td></tr>
<tr><th>Retest Evidence</th><td class=mono>{e(rrun.name) if rrun else '—'}{retest_sha}</td></tr>
<tr><th>Waiver Reason</th><td>{e(r.waiver_reason or '—')}</td></tr>
<tr><th>Closure</th><td>{e(closer.email) if closer else '—'}{closed_ts}</td></tr>
</table>"""


# =====================================================================
# 3. Calibration Manager
# =====================================================================


class CalibrationIn(BaseModel):
    sensor_name: str = Field(min_length=1, max_length=200)
    serial_number: str = Field("", max_length=100)
    channel_pattern: str = Field(min_length=1, max_length=255)
    cert_number: str = Field(min_length=1, max_length=100)
    lab_name: str = Field("", max_length=200)
    uncertainty: str = Field("", max_length=100)
    calibrated_at: datetime
    expires_at: datetime
    asset_id: uuid.UUID | None = None
    org_wide: bool = False


def _cert_out(cert: CalibrationCert, now: datetime | None = None) -> dict:
    ts = now or datetime.now(UTC)
    exp = _aware(cert.expires_at)
    is_expired = cert.status == "active" and exp <= ts
    eff = "revoked" if cert.status == "revoked" else "expired" if is_expired else "active"
    return {
        "id": cert.id,
        "program_id": cert.program_id,
        "asset_id": cert.asset_id,
        "sensor_name": cert.sensor_name,
        "serial_number": cert.serial_number,
        "channel_pattern": cert.channel_pattern,
        "cert_number": cert.cert_number,
        "lab_name": cert.lab_name,
        "uncertainty": cert.uncertainty,
        "calibrated_at": _aware(cert.calibrated_at),
        "expires_at": exp,
        "status": cert.status,
        "effective_status": eff,
        "is_expired": is_expired,
        "created_at": cert.created_at,
    }


def calibration_status_for_run(db: Session, run: Run) -> dict:
    """Evaluate active/expired/revoked calibration certs and uncovered channels for a run."""
    now = datetime.now(UTC)
    certs = db.scalars(
        select(CalibrationCert).where(
            CalibrationCert.org_id == run.org_id,
            (CalibrationCert.program_id == run.program_id) | (CalibrationCert.program_id.is_(None)),
        )
    ).all()
    run_channels = list(db.scalars(select(Channel.name).where(Channel.run_id == run.id).order_by(Channel.name)))

    applicable: list[tuple[CalibrationCert, list[str]]] = []
    for cert in certs:
        if cert.asset_id is not None and cert.asset_id != run.asset_id:
            continue
        matched = [ch for ch in run_channels if fnmatch.fnmatchcase(ch, cert.channel_pattern)]
        asset_linked = cert.asset_id is not None and cert.asset_id == run.asset_id
        if matched or asset_linked:
            applicable.append((cert, matched))

    expired, revoked, valid = [], [], []
    covered_channels: set[str] = set()
    for cert, matched in applicable:
        info = {**_cert_out(cert, now), "matched_channels": matched[:25]}
        if cert.status == "revoked":
            revoked.append(info)
        elif _aware(cert.expires_at) <= now:
            expired.append(info)
        else:
            valid.append(info)
            covered_channels.update(matched)

    missing_channels = [ch for ch in run_channels if ch not in covered_channels]
    return {
        "run_id": run.id,
        "asset_id": run.asset_id,
        "ok": len(expired) == 0,
        "expired": expired,
        "revoked": revoked,
        "valid": valid,
        "missing_channels": missing_channels,
        "all_covered": len(missing_channels) == 0,
    }


def expired_certs_for_run(db: Session, run: Run) -> list[CalibrationCert]:
    """Return active CalibrationCert rows that are expired and apply to this run (by linked asset or channel)."""
    now = datetime.now(UTC)
    certs = db.scalars(
        select(CalibrationCert).where(
            CalibrationCert.org_id == run.org_id,
            CalibrationCert.status == "active",
            (CalibrationCert.program_id == run.program_id) | (CalibrationCert.program_id.is_(None)),
        )
    ).all()
    run_channels = list(db.scalars(select(Channel.name).where(Channel.run_id == run.id)))
    out = []
    for cert in certs:
        if _aware(cert.expires_at) > now:
            continue
        if cert.asset_id is not None:
            if cert.asset_id == run.asset_id:
                out.append(cert)
            continue
        if any(fnmatch.fnmatchcase(ch, cert.channel_pattern) for ch in run_channels):
            out.append(cert)
    return out


@router.get("/programs/{program_id}/calibrations")
def list_calibrations(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    now = datetime.now(UTC)
    certs = db.scalars(
        select(CalibrationCert)
        .where(
            CalibrationCert.org_id == c.org.id,
            (CalibrationCert.program_id == p.id) | (CalibrationCert.program_id.is_(None)),
        )
        .order_by(CalibrationCert.expires_at)
    )
    return [_cert_out(x, now) for x in certs]


@router.post("/programs/{program_id}/calibrations", status_code=201)
def create_calibration(
    program_id: uuid.UUID, body: CalibrationIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)
):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    _check_asset(db, c.org.id, body.asset_id)
    if body.org_wide and "org_admin" not in c.roles:
        raise HTTPException(403, "only org_admin can register org-wide calibration certs")
    if _aware(body.expires_at) <= _aware(body.calibrated_at):
        raise HTTPException(422, "expires_at must be after calibrated_at")
    cert = CalibrationCert(
        org_id=c.org.id,
        program_id=None if body.org_wide else p.id,
        asset_id=body.asset_id,
        sensor_name=body.sensor_name,
        serial_number=body.serial_number,
        channel_pattern=body.channel_pattern,
        cert_number=body.cert_number,
        lab_name=body.lab_name,
        uncertainty=body.uncertainty,
        calibrated_at=_aware(body.calibrated_at),
        expires_at=_aware(body.expires_at),
        created_by=c.user.id,
    )
    db.add(cert)
    db.flush()
    c.audit(
        db,
        "calibration.create",
        "calibration_cert",
        cert.id,
        cert_number=cert.cert_number,
        sensor=cert.sensor_name,
        pattern=cert.channel_pattern,
    )
    db.commit()
    return _cert_out(cert)


@router.post("/calibrations/{cert_id}/revoke")
def revoke_calibration(cert_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    cert = db.scalar(select(CalibrationCert).where(CalibrationCert.id == cert_id, CalibrationCert.org_id == c.org.id))
    if cert is None:
        raise HTTPException(404, "calibration certificate not found")
    if cert.program_id is not None:
        _, role = _member(db, c, cert.program_id)
        _can_write(c, role)
    else:
        c.require("org_admin")
    cert.status = "revoked"
    c.audit(db, "calibration.revoke", "calibration_cert", cert.id, cert_number=cert.cert_number)
    db.commit()
    return _cert_out(cert)


@router.get("/programs/{program_id}/calibration-check")
def check_program_calibration(
    program_id: uuid.UUID, run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)
):
    p, _ = _member(db, c, program_id)
    run = _check_run(db, c.org.id, p.id, run_id)
    assert run is not None
    return calibration_status_for_run(db, run)


@router.get("/runs/{run_id}/calibration-status")
def check_run_calibration(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    run, _ = _run(db, c, run_id)
    return calibration_status_for_run(db, run)


# =====================================================================
# 4. HIL Bench Manager
# =====================================================================


class BenchIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    location: str = Field("", max_length=200)
    hardware_stack: str = Field("", max_length=5000)
    icd_summary: str = Field("", max_length=5000)
    status: Literal["available", "maintenance", "offline"] = "available"


class BenchPatch(BaseModel):
    location: str | None = Field(None, max_length=200)
    hardware_stack: str | None = Field(None, max_length=5000)
    icd_summary: str | None = Field(None, max_length=5000)
    status: Literal["available", "maintenance", "offline"] | None = None


class BookingIn(BaseModel):
    bench_id: uuid.UUID
    title: str = Field(min_length=1, max_length=300)
    firmware_version: str = Field("", max_length=200)
    setup_notes: str = Field("", max_length=5000)
    start_at: datetime
    end_at: datetime
    run_id: uuid.UUID | None = None
    flight_compare_run_id: uuid.UUID | None = None


class BookingPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    firmware_version: str | None = Field(None, max_length=200)
    setup_notes: str | None = Field(None, max_length=5000)
    start_at: datetime | None = None
    end_at: datetime | None = None
    run_id: uuid.UUID | None = None
    flight_compare_run_id: uuid.UUID | None = None
    status: Literal["scheduled", "active", "completed", "cancelled"] | None = None


def _bench_out(b: HilBench) -> dict:
    return {
        "id": b.id,
        "name": b.name,
        "location": b.location,
        "hardware_stack": b.hardware_stack,
        "icd_summary": b.icd_summary,
        "status": b.status,
        "created_at": b.created_at,
    }


def _booking_out(b: HilBooking, bench_name: str = "") -> dict:
    return {
        "id": b.id,
        "bench_id": b.bench_id,
        "bench_name": bench_name,
        "program_id": b.program_id,
        "title": b.title,
        "firmware_version": b.firmware_version,
        "setup_notes": b.setup_notes,
        "start_at": _aware(b.start_at),
        "end_at": _aware(b.end_at),
        "run_id": b.run_id,
        "flight_compare_run_id": b.flight_compare_run_id,
        "status": b.status,
        "created_at": b.created_at,
    }


def _check_booking_overlap(
    db: Session,
    bench_id: uuid.UUID,
    start_at: datetime,
    end_at: datetime,
    exclude_id: uuid.UUID | None = None,
):
    q = select(HilBooking).where(
        HilBooking.bench_id == bench_id,
        HilBooking.status != "cancelled",
        HilBooking.start_at < end_at,
        HilBooking.end_at > start_at,
    )
    if exclude_id is not None:
        q = q.where(HilBooking.id != exclude_id)
    conflict = db.scalar(q)
    if conflict is not None:
        win = f"{_aware(conflict.start_at).isoformat()} – {_aware(conflict.end_at).isoformat()}"
        raise HTTPException(409, f"HIL bench already booked ({conflict.title}: {win})")


@router.get("/hil/benches")
def list_hil_benches(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    if not _readable_programs(db, c) and "org_admin" not in c.roles:
        raise HTTPException(403, "no program access")
    rows = db.scalars(select(HilBench).where(HilBench.org_id == c.org.id).order_by(HilBench.name))
    return [_bench_out(b) for b in rows]


@router.post("/hil/benches", status_code=201)
def create_hil_bench(body: BenchIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    c.require("org_admin", "program_lead", "test_engineer")
    b = HilBench(org_id=c.org.id, **body.model_dump())
    db.add(b)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"HIL bench {body.name} already exists") from None
    c.audit(db, "hil_bench.create", "hil_bench", b.id, name=b.name)
    db.commit()
    return _bench_out(b)


@router.patch("/hil/benches/{bench_id}")
def patch_hil_bench(bench_id: uuid.UUID, body: BenchPatch, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    c.require("org_admin", "program_lead", "test_engineer")
    b = db.scalar(select(HilBench).where(HilBench.id == bench_id, HilBench.org_id == c.org.id))
    if b is None:
        raise HTTPException(404, "HIL bench not found")
    ch = body.model_dump(exclude_unset=True)
    for k, v in ch.items():
        setattr(b, k, v)
    c.audit(db, "hil_bench.update", "hil_bench", b.id, fields=sorted(ch))
    db.commit()
    return _bench_out(b)


@router.get("/programs/{program_id}/hil-bookings")
def list_hil_bookings(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    rows = db.execute(
        select(HilBooking, HilBench.name)
        .join(HilBench, HilBench.id == HilBooking.bench_id)
        .where(HilBooking.program_id == p.id)
        .order_by(HilBooking.start_at.desc())
    ).all()
    return [_booking_out(b, name) for b, name in rows]


@router.post("/programs/{program_id}/hil-bookings", status_code=201)
def create_hil_booking(program_id: uuid.UUID, body: BookingIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    bench = db.scalar(select(HilBench).where(HilBench.id == body.bench_id, HilBench.org_id == c.org.id))
    if bench is None:
        raise HTTPException(404, "HIL bench not found")
    if bench.status == "offline":
        raise HTTPException(409, f"HIL bench {bench.name} is offline")
    start_at, end_at = _aware(body.start_at), _aware(body.end_at)
    if end_at <= start_at:
        raise HTTPException(422, "end_at must be after start_at")
    _check_booking_overlap(db, bench.id, start_at, end_at)
    _check_run(db, c.org.id, p.id, body.run_id)
    _check_run(db, c.org.id, p.id, body.flight_compare_run_id)

    bk = HilBooking(
        org_id=c.org.id,
        bench_id=bench.id,
        program_id=p.id,
        title=body.title,
        firmware_version=body.firmware_version,
        setup_notes=body.setup_notes,
        start_at=start_at,
        end_at=end_at,
        run_id=body.run_id,
        flight_compare_run_id=body.flight_compare_run_id,
        booked_by=c.user.id,
    )
    db.add(bk)
    db.flush()
    c.audit(db, "hil_booking.create", "hil_booking", bk.id, bench=bench.name, title=bk.title)
    db.commit()
    return _booking_out(bk, bench.name)


@router.patch("/hil-bookings/{booking_id}")
def patch_hil_booking(booking_id: uuid.UUID, body: BookingPatch, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    bk = db.scalar(select(HilBooking).where(HilBooking.id == booking_id, HilBooking.org_id == c.org.id))
    if bk is None:
        raise HTTPException(404, "HIL booking not found")
    _, role = _member(db, c, bk.program_id)
    _can_write(c, role)
    ch = body.model_dump(exclude_unset=True)
    if "run_id" in ch:
        _check_run(db, c.org.id, bk.program_id, ch["run_id"])
    if "flight_compare_run_id" in ch:
        _check_run(db, c.org.id, bk.program_id, ch["flight_compare_run_id"])
    new_start = _aware(ch["start_at"]) if ch.get("start_at") else _aware(bk.start_at)
    new_end = _aware(ch["end_at"]) if ch.get("end_at") else _aware(bk.end_at)
    if new_end <= new_start:
        raise HTTPException(422, "end_at must be after start_at")
    new_status = ch.get("status", bk.status)
    if new_status != "cancelled":
        _check_booking_overlap(db, bk.bench_id, new_start, new_end, exclude_id=bk.id)
    for k, v in ch.items():
        setattr(bk, k, _aware(v) if k in ("start_at", "end_at") and v is not None else v)
    c.audit(db, "hil_booking.update", "hil_booking", bk.id, fields=sorted(ch))
    db.commit()
    bench = db.get(HilBench, bk.bench_id)
    return _booking_out(bk, bench.name if bench else "")


@router.get("/hil-bookings/{booking_id}/compare")
def compare_hil_vs_flight(booking_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    bk = db.scalar(select(HilBooking).where(HilBooking.id == booking_id, HilBooking.org_id == c.org.id))
    if bk is None:
        raise HTTPException(404, "HIL booking not found")
    _member(db, c, bk.program_id)
    if bk.run_id is None or bk.flight_compare_run_id is None:
        raise HTTPException(409, "link both a HIL run and a flight comparison run first")
    hil_run = db.get(Run, bk.run_id)
    flt_run = db.get(Run, bk.flight_compare_run_id)
    if hil_run is None or flt_run is None or hil_run.status != "ready" or flt_run.status != "ready":
        raise HTTPException(409, "both HIL and flight runs must be ready")

    hil_ch = {ch.name: ch for ch in db.scalars(select(Channel).where(Channel.run_id == hil_run.id))}
    flt_ch = {ch.name: ch for ch in db.scalars(select(Channel).where(Channel.run_id == flt_run.id))}
    shared_names = sorted(set(hil_ch) & set(flt_ch))[:40]
    metrics = []
    for name in shared_names:
        hc, fc = hil_ch[name], flt_ch[name]
        th_ns, vh = storage.fetch_channel(hil_run.id, hc.id)
        tf_ns, vf = storage.fetch_channel(flt_run.id, fc.id)
        if not len(th_ns) or not len(tf_ns) or hil_run.t_start_ns is None or flt_run.t_start_ns is None:
            continue
        th = (th_ns - hil_run.t_start_ns) / 1e9
        tf = (tf_ns - flt_run.t_start_ns) / 1e9
        lo, hi = max(float(th[0]), float(tf[0])), min(float(th[-1]), float(tf[-1]))
        aligned = "run_relative"
        if hi <= lo:
            # Different boot lead-ins (e.g. HIL starts at 0 s vs flight takeoff at 370 s): align to each signal's start
            th = th - float(th[0])
            tf = tf - float(tf[0])
            lo, hi = 0.0, min(float(th[-1]), float(tf[-1]))
            aligned = "signal_start"
        if hi <= lo:
            continue
        mask = (tf >= lo) & (tf <= hi)
        tf_ov, vf_ov = tf[mask], vf[mask]
        if not len(tf_ov):
            continue
        vh_interp = np.interp(tf_ov, th, vh)
        diff = vh_interp - vf_ov
        metrics.append(
            {
                "channel": name,
                "unit": fc.unit or hc.unit,
                "aligned": aligned,
                "samples": int(len(tf_ov)),
                "rms_error": float(np.sqrt(np.mean(diff**2))),
                "peak_diff": float(np.max(np.abs(diff))),
                "mean_bias": float(np.mean(diff)),
                "hil_min": float(hc.v_min),
                "hil_max": float(hc.v_max),
                "flight_min": float(fc.v_min),
                "flight_max": float(fc.v_max),
            }
        )
    return {
        "booking_id": bk.id,
        "hil_run": {"id": hil_run.id, "name": hil_run.name, "sha256": hil_run.sha256},
        "flight_run": {"id": flt_run.id, "name": flt_run.name, "sha256": flt_run.sha256},
        "shared_channels": len(metrics),
        "channels": metrics,
    }
