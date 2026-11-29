"""Post-ingest pipeline for one run: derived channels (program formulas) → limit checks.

Runs automatically after every ingest and again whenever a program's formulas or limits change.
Idempotent: derived channels and check results for the run are recomputed from scratch.
"""

import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import checks, storage
from .formulas import FormulaError, compile_formula
from .models import Channel, CheckResult, Formula, Limit, Run, TestPlan, TestPoint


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

    # 2. limit checks for every test point in the program
    db.execute(delete(CheckResult).where(CheckResult.run_id == run.id))
    limits = db.scalars(select(Limit).join(TestPoint, TestPoint.id == Limit.test_point_id)
                        .join(TestPlan, TestPlan.id == TestPoint.plan_id)
                        .where(TestPlan.program_id == run.program_id)).all()
    failed = 0
    for lim in limits:
        d = get(lim.channel)
        if d is None or not len(d[0]):
            db.add(CheckResult(limit_id=lim.id, test_point_id=lim.test_point_id, run_id=run.id, passed=None,
                               detail=f"channel {lim.channel!r} not in this run"))
            continue
        r = checks.evaluate(lim.kind, lim.lo, lim.hi, lim.window_s, *d)
        t0 = None if r.t0_ns is None else (r.t0_ns - run.t_start_ns) / 1e9
        t1 = None if r.t1_ns is None else (r.t1_ns - run.t_start_ns) / 1e9
        db.add(CheckResult(limit_id=lim.id, test_point_id=lim.test_point_id, run_id=run.id, passed=r.passed,
                           observed=r.observed, detail=r.detail, t0=t0, t1=t1))
        failed += not r.passed
    db.flush()
    return {"derived": derived, "formula_errors": errors, "checks": len(limits), "failed": failed}


def verdict(results: list[bool | None]) -> str:
    """Test point verdict on one run from its limits' results."""
    if not results or all(r is None for r in results):
        return "no_data"
    if any(r is False for r in results):
        return "fail"
    return "pass" if all(r is True for r in results) else "partial"
