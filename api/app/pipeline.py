"""Post-ingest pipeline for one run: derived channels (program formulas) → limit checks.

Runs automatically after every ingest and again whenever a program's formulas or limits change.
Idempotent: derived channels and check results for the run are recomputed from scratch.
"""

import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import checks, storage
from .formulas import FormulaError, compile_formula
from .models import Channel, CheckResult, Formula, Limit, Run, TestPlan, TestPoint, TestPointRun


def refresh(db: Session, run: Run) -> dict:
    chans = {c.name: c for c in db.scalars(select(Channel).where(Channel.run_id == run.id))}
    cache: dict[str, tuple[np.ndarray, np.ndarray] | None] = {}

    def get(name: str):
        if name not in cache:
            c = chans.get(name)
            cache[name] = storage.fetch_channel(run.id, c.id) if c else None
        return cache[name]

    # 1. derived channels — drop previous, recompute in dependency order (formulas may use other formulas)
    old = [c for c in chans.values() if c.formula is not None]
    storage.delete_channel_samples(run.id, [c.id for c in old])
    for c in old:
        db.delete(c)
        del chans[c.name]
    db.flush()
    pending = list(db.scalars(select(Formula).where(Formula.program_id == run.program_id).order_by(Formula.created_at)))
    derived, errors = 0, {}
    progress = True
    while pending and progress:
        progress = False
        for f in list(pending):
            try:
                comp = compile_formula(f.expression)
            except FormulaError as e:
                pending.remove(f)
                errors[f.name] = str(e)
                continue
            if any(get(n) is None for n in comp.inputs):
                continue  # inputs not (yet) available; maybe another formula provides them
            pending.remove(f)
            progress = True
            if f.name in chans:
                errors[f.name] = "name collides with an existing channel"
                continue
            try:
                t, v = comp.evaluate(get)
            except FormulaError as e:
                errors[f.name] = str(e)
                continue
            ok = np.isfinite(v)
            t, v = t[ok], v[ok]
            if not len(v):
                errors[f.name] = "no finite values"
                continue
            ch = Channel(run_id=run.id, name=f.name, unit=f.unit, sample_count=len(v), v_min=float(v.min()),
                         v_max=float(v.max()), v_mean=float(v.mean()), formula=f.expression)
            db.add(ch)
            db.flush()
            storage.insert_samples(run.id, ch.id, t, v)
            chans[f.name], cache[f.name] = ch, (t, v)
            derived += 1

    # 2. limit checks: test points linked to this run, plus program-wide ones, each inside its evaluation window
    db.execute(delete(CheckResult).where(CheckResult.run_id == run.id))
    linked = set(db.scalars(select(TestPointRun.test_point_id).where(TestPointRun.run_id == run.id)))
    rows = db.execute(select(Limit, TestPoint).join(TestPoint, TestPoint.id == Limit.test_point_id)
                      .join(TestPlan, TestPlan.id == TestPoint.plan_id)
                      .where(TestPlan.program_id == run.program_id)).all()
    failed = checked = 0
    for lim, tp in rows:
        if tp.scope != "program" and tp.id not in linked:
            continue
        checked += 1
        r = _check(lim, tp, get)
        t0 = None if r.t0_ns is None else (r.t0_ns - run.t_start_ns) / 1e9
        t1 = None if r.t1_ns is None else (r.t1_ns - run.t_start_ns) / 1e9
        db.add(CheckResult(limit_id=lim.id, test_point_id=lim.test_point_id, run_id=run.id, passed=r.passed,
                           observed=r.observed, detail=r.detail, t0=t0, t1=t1))
        failed += r.passed is False
    db.flush()
    return {"derived": derived, "formula_errors": errors, "checks": checked, "failed": failed}


def _check(lim: Limit, tp: TestPoint, get) -> checks.Verdict:
    d = get(lim.channel)
    if d is None or not len(d[0]):
        return checks.Verdict(None, None, f"channel {lim.channel!r} not in this run", None, None)
    win = None
    if tp.window_channel:
        w = get(tp.window_channel)
        if w is None or not len(w[0]):
            return checks.Verdict(None, None, f"window channel {tp.window_channel!r} not in this run", None, None)
        win = checks.window_mask(d[0], *w, tp.window_op, tp.window_value)
    return checks.evaluate(lim.kind, lim.lo, lim.hi, lim.window_s, *d, win=win)


def verdict(results: list[bool | None]) -> str:
    """Test point verdict on one run from its limits' results."""
    if not results or all(r is None for r in results):
        return "no_data"
    if any(r is False for r in results):
        return "fail"
    return "pass" if all(r is True for r in results) else "partial"


def link(db: Session, program_id, run_id, test_point_ids, user_id) -> list[TestPoint]:
    """Link a run to test points of the same program (idempotent). Raises LookupError for a foreign id."""
    ids = set(test_point_ids)
    if not ids:
        return []
    tps = check_points(db, program_id, ids)
    have = set(db.scalars(select(TestPointRun.test_point_id).where(TestPointRun.run_id == run_id,
                                                                    TestPointRun.test_point_id.in_(ids))))
    for tp in tps:
        if tp.id not in have:
            db.add(TestPointRun(test_point_id=tp.id, run_id=run_id, created_by=user_id))
    db.flush()
    return list(tps)


def check_points(db: Session, program_id, test_point_ids) -> list[TestPoint]:
    """The test points, if every id belongs to this program; LookupError otherwise."""
    ids = set(test_point_ids)
    if not ids:
        return []
    tps = db.scalars(select(TestPoint).join(TestPlan, TestPlan.id == TestPoint.plan_id)
                     .where(TestPoint.id.in_(ids), TestPlan.program_id == program_id)).all()
    if len(tps) != len(ids):
        raise LookupError("test point not found in this program")
    return list(tps)
