"""Investigations for the AI analyst (Ask AI): everything an expert would pull together before writing up a problem.

  trends        - which learned features of this asset have been drifting run after run (catch wear before failure)
  what_changed  - firmware / hardware / parameter changes vs the previous run, and whether a changed value was ever
                  flown in a run the engine found clean (config risk)
  similar_cases - earlier runs whose findings broke the same channels, with what engineers recorded (findings,
                  comments, FRACAS root cause / corrective action): the organisation's memory
  investigate   - all of the above + run health in one bundle, so the model reasons over one piece of evidence
All data-driven: no fault catalogue; past cases are this organisation's own records.
"""

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, learned, storage
from .access import _readable_programs
from .models import Finding, FindingComment, FracasReport, Run


def _peers(db: Session, run: Run, limit: int = 30) -> list[Run]:
    """Runs of the same asset (else same program + format), oldest first, ending with this run."""
    q = select(Run).where(Run.status == "ready", Run.created_at <= run.created_at, Run.org_id == run.org_id)
    q = q.where(Run.asset_id == run.asset_id) if run.asset_id else q.where(
        Run.program_id == run.program_id, Run.format == run.format)
    return list(reversed(list(db.scalars(q.order_by(Run.created_at.desc()).limit(limit)))))


def trends(db: Session, run: Run) -> dict:
    """Features whose per-run median moves the same way run after run and now sits beyond the early runs."""
    peers = _peers(db, run)
    feats = []
    for r in peers:
        data = storage.get_derived(f"features/{r.id}.npz")
        if data:
            feats.append((r, learned.from_bytes(data)))
    if len(feats) < 4:
        return {"runs": len(feats), "needs": 4, "trends": []}
    cols = sorted(set.intersection(*[set(f[1][0]) for f in feats]))
    with np.errstate(all="ignore"):
        meds = np.array([np.nanmedian(learned._align(cols, f[1]), 0) for f in feats])  # runs x features
        spread = np.nanmedian([np.nanpercentile(learned._align(cols, f[1]), 75, 0)
                               - np.nanpercentile(learned._align(cols, f[1]), 25, 0) for f in feats], 0)
    n = len(feats)
    rank = np.arange(n)
    out = []
    early = max(2, n // 2)
    for j, c in enumerate(cols):
        y = meds[:, j]
        if not np.isfinite(y).all() or np.ptp(y) == 0 or not spread[j] > 0:
            continue
        rho = np.corrcoef(rank, np.argsort(np.argsort(y)))[0, 1]  # Spearman: monotonic, not just linear
        lo, hi = y[:early].min(), y[:early].max()
        beyond = (y[-1] - hi) / spread[j] if rho > 0 else (lo - y[-1]) / spread[j]
        if abs(rho) >= 0.8 and beyond > 1:
            out.append({"feature": c, "channel": learned.channel_of(c), "direction": "rising" if rho > 0 else "falling",
                        "monotonic": round(float(rho), 2), "first": float(y[0]), "latest": float(y[-1]),
                        "beyond_early_runs_x_spread": round(float(beyond), 1)})
    out.sort(key=lambda x: -x["beyond_early_runs_x_spread"] * abs(x["monotonic"]))
    return {"runs": n, "run_names": [f[0].name for f in feats], "trends": out[:15]}


def what_changed(db: Session, run: Run) -> dict:
    """Config diff vs the previous run of the same vehicle, plus: values never flown before in a clean run."""
    prev = config.previous_run(db, run)
    this = config.config_of(run)
    out: dict = {"previous": None, "identity": [], "changed": [], "never_clean": []}
    if prev is not None:
        d = config.diff(this, config.config_of(prev))
        out.update(previous={"run_id": str(prev.id), "run": prev.name}, identity=d["identity"],
                   changed=d["changed"][:50], only_this=d["only_this"][:20])
    clean = [r for r in _peers(db, run)[:-1]
             if not ((r.meta or {}).get("health") or {}).get("learned", {}).get("flagged")]
    pa = this["parameters"]
    if pa and clean:
        seen: dict[str, set] = {}
        for r in clean:
            for k, v in ((r.meta or {}).get("parameters") or {}).items():
                seen.setdefault(k, set()).add(v)
        out["never_clean"] = [{"name": k, "value": v, "clean_values": sorted(seen[k], key=str)[:5]}
                              for k, v in pa.items() if k in seen and v not in seen[k]][:30]
        out["clean_runs_compared"] = len(clean)
    return out


def _signature(run: Run) -> list[set[str]]:
    h = (run.meta or {}).get("health") or {}
    return [set(f.get("channels") or [f.get("channel")]) for f in h.get("findings", [])
            if f.get("kind") in ("learned", "transient", "incident", "stuck", "dropout", "disagree")
            and f.get("severity") != "info"]


def similar_cases(db: Session, c, run: Run, limit: int = 8) -> dict:
    """Earlier runs (any program the user can read) whose findings broke the same channels, with what engineers
    recorded about them."""
    mine = _signature(run)
    if not mine:
        return {"cases": [], "note": "this run has no findings to match"}
    progs = _readable_programs(db, c)
    q = select(Run).where(Run.org_id == run.org_id, Run.id != run.id, Run.status == "ready",
                          Run.program_id.in_(progs)).order_by(Run.created_at.desc()).limit(500)
    scored = []
    for r in db.scalars(q):
        best = 0.0
        for a in mine:
            for b in _signature(r):
                best = max(best, len(a & b) / len(a | b))
        if best >= 0.3:
            scored.append((best, r))
    scored.sort(key=lambda x: -x[0])
    cases = []
    for sim, r in scored[:limit]:
        notes = []
        for f in db.scalars(select(Finding).where(Finding.run_id == r.id)):
            comments = [x.body[:300] for x in db.scalars(select(FindingComment).where(
                FindingComment.finding_id == f.id).order_by(FindingComment.created_at))]
            notes.append({"finding": f.title, "status": f.status, "body": f.body[:500], "comments": comments[:5]})
        for fr in db.scalars(select(FracasReport).where(FracasReport.failure_run_id == r.id)):
            notes.append({"fracas": fr.code, "status": fr.status, "failure_mode": fr.failure_mode[:300],
                          "root_cause": fr.root_cause[:500], "corrective_action": fr.corrective_action[:500]})
        top = next((f["text"] for f in ((r.meta or {}).get("health") or {}).get("findings", [])
                    if f.get("severity") != "info"), "")
        cases.append({"run_id": str(r.id), "run": r.name, "date": r.created_at.isoformat(),
                      "similarity": round(sim, 2), "their_finding": top[:300], "engineer_records": notes,
                      "run_notes": (r.notes or "")[:300]})
    return {"cases": cases}


def investigate(db: Session, c, run: Run) -> dict:
    from . import health

    h = (run.meta or {}).get("health") or health.run_scan(db, run)
    top = [{k: f.get(k) for k in ("severity", "kind", "channel", "t", "text")}
           for f in h.get("findings", []) if f.get("severity") != "info"][:12]
    return {"run": run.name, "learned": h.get("learned"), "findings": top, "what_changed": what_changed(db, run),
            "similar_cases": similar_cases(db, c, run)["cases"][:5], "trends": trends(db, run)["trends"][:8]}
