"""AI watch: explainable change + dropout detection on every channel of a run (live or recorded).

For each channel, the recent window's median is compared with the preceding baseline window:
    score = (median_recent - median_base) / (IQR_base / 1.349)        robust σ; noise and spikes don't move it
|score| >= K → "changed"; samples in the baseline but none in the recent window → "stopped reporting".
Runs as one ClickHouse aggregation over all channels (thousands per run). The live agent scans live feeds every
10 s and posts WATCH events; the AI analyst calls it as a tool to explain what changed.
"""

import re
import uuid

import numpy as np
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .access import _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Channel, Run

router = APIRouter()

K = 3.0
MIN_BASE, MIN_RECENT = 20, 5
# bookkeeping signals that always move: not engineering changes
_SKIP = re.compile(r"(timestamp|time_usec|time_boot|uptime|_count\b|counter|\.seq$|reset|_ms$|\.time$)", re.I)

Stats = dict[str, tuple[int, float, float, float, int, float]]  # channel_id → (n_base, q25, q50, q75, n_recent, r50)


def window_stats_np(series: dict[str, tuple[np.ndarray, np.ndarray]], t_end_ns: int, base_s: float,
                    recent_s: float) -> Stats:
    """Reference implementation of storage.window_stats on in-memory arrays: same windows, and the same order
    statistic as ClickHouse quantileExact (sorted[floor(q·n)]), so both paths agree sample-for-sample."""
    r0, b0 = t_end_ns - int(recent_s * 1e9), t_end_ns - int((base_s + recent_s) * 1e9)

    def q(x: np.ndarray, level: float) -> float:
        return float(np.sort(x)[min(int(level * len(x)), len(x) - 1)]) if len(x) else float("nan")

    out: Stats = {}
    for cid, (t, v) in series.items():
        b, r = v[(t >= b0) & (t < r0)], v[(t >= r0) & (t <= t_end_ns)]
        if len(b) or len(r):
            out[cid] = (len(b), q(b, 0.25), q(b, 0.5), q(b, 0.75), len(r), q(r, 0.5))
    return out


def detect(stats: Stats, meta: dict[str, tuple[str, str]], k: float = K, limit: int = 8) -> list[dict]:
    """meta: channel_id → (name, unit). Most significant first."""
    found = []
    for cid, (nb, q25, q50, q75, nr, r50) in stats.items():
        name, unit = meta.get(cid, ("", ""))
        if not name or _SKIP.search(name) or nb < MIN_BASE:
            continue
        u = f" {unit}" if unit else ""
        if nr == 0:
            found.append({"channel": name, "unit": unit, "kind": "dropout", "score": float("inf"), "before": q50,
                          "after": None, "text": f"{name} stopped reporting (was {q50:.4g}{u})"})
            continue
        if nr < MIN_RECENT:
            continue
        spread = max((q75 - q25) / 1.349, 1e-9 + 1e-3 * abs(q50))  # flat signals: changes of ≥0.3 % still count
        score = (r50 - q50) / spread
        if abs(score) >= k:
            verb = "rose" if score > 0 else "fell"
            found.append({"channel": name, "unit": unit, "kind": "change", "score": round(float(score), 1),
                          "before": q50, "after": r50,
                          "text": f"{name} {verb} from {q50:.4g} to {r50:.4g}{u} ({abs(score):.1f}σ)"})
    found.sort(key=lambda a: -abs(a["score"]))
    return found[:limit]


def scan(db: Session, run: Run, t_end_ns: int | None = None, base_s: float = 60, recent_s: float = 15,
         k: float = K) -> dict:
    t_end = t_end_ns or run.t_end_ns
    if t_end is None:
        return {"t_end_s": None, "findings": []}
    meta = {str(c.id): (c.name, c.unit) for c in db.scalars(select(Channel).where(Channel.run_id == run.id))}
    stats = storage.window_stats(run.id, t_end, base_s, recent_s)
    return {"t_end_s": (t_end - run.t_start_ns) / 1e9, "baseline_s": base_s, "recent_s": recent_s,
            "findings": detect(stats, meta, k)}


def scan_run_id(db: Session, run_id: uuid.UUID, at_s: float | None, **kw) -> dict:
    run = db.get(Run, run_id)
    t_end = run.t_start_ns + int(at_s * 1e9) if at_s is not None and run.t_start_ns is not None else None
    return {"run": run.name, **scan(db, run, t_end, **kw)}


@router.get("/runs/{run_id}/watch")
def run_watch(run_id: uuid.UUID, at_s: float | None = None, baseline_s: float = Query(60, gt=0, le=3600),
              recent_s: float = Query(15, gt=0, le=600), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """What changed at `at_s` (s from run start; default: latest data) vs the baseline before it."""
    r, _ = _run(db, c, run_id)
    return scan_run_id(db, r.id, at_s, base_s=baseline_s, recent_s=recent_s)
