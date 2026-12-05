"""Run health: what an experienced test engineer looks for in a new recording, done automatically on every ingest.

Nothing here is a list of known faults. Two layers, for any data source:
  learned    - this asset's normal learned from its own earlier runs (learned.py): channels that leave how they
               normally move together, found without naming a single channel
  signal     - generic signal-quality checks that need no history: dropout (channels that stop together), stuck
               (a moving signal frozen), clipping (pinned at an extreme), spikes, disagree (redundant instances X vs
               X[i] parting ways), incident (several channels misbehaving within 2 s), events the vehicle logged
Every finding names its channels, time and the numbers behind it. The language model explains them; it does not
invent them.
"""

import time
import uuid
from collections import defaultdict

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from scipy.ndimage import median_filter
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from . import learned, storage
from .access import _can_write, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Channel, Run

router = APIRouter()

MIN_N = 50  # fewer samples than this: no statistics worth stating
SCAN_BUDGET = 60_000_000  # ponytail: samples fetched per scan; past it, the largest channels are skipped (noted)
HISTORY_RUNS = 10
# Nothing below looks at a channel's NAME to decide what it is: angles, rolling counters and redundant sensors are
# recognised from their values, so a satellite, ship or rocket format with its own naming works the same.
_TURNS = (360.0, 2 * np.pi, 36000.0)  # a full turn in deg, rad, centi-deg


def _period(v: np.ndarray) -> float | None:
    """Full turn of a wrapping channel - an angle (heading 359 -> 0) or a rolling counter (255 -> 0) - recognised
    from its values: it rarely jumps by about its whole range while every other step is small. None otherwise."""
    if len(v) < MIN_N:
        return None
    lo, hi = float(v.min()), float(v.max())
    span = hi - lo
    d = np.abs(np.diff(v))
    big = d > 0.5 * span
    if span <= 0 or not big.any() or big.mean() > 0.01 or big.all() or np.median(d[~big]) > 0.05 * span:
        return None
    a, b = v[:-1][big], v[1:][big]  # a wrap goes from one end of the range to the other; a spike goes out and back
    edge = 0.1 * span
    ends = ((a > hi - edge) & (b < lo + edge)) | ((a < lo + edge) & (b > hi - edge))
    if ends.mean() < 0.8:
        return None
    est = float(np.median(d[big]) + np.median(d[~big]))  # 359 -> 0 jumps 359 of a 360 turn
    return next((p for p in _TURNS if abs(est - p) <= 0.05 * p), est)


def _f(x) -> float:
    return float(round(float(x), 6))


def _moving(v: np.ndarray) -> bool:
    """A continuous measurement (not a mode, flag, counter or setpoint): many distinct values, rarely repeats."""
    if len(v) < MIN_N:
        return False
    uniq = len(np.unique(v[:: max(1, len(v) // 20000)]))
    return uniq > 50 and np.mean(np.diff(v) == 0) < 0.5


def quality(name: str, unit: str, t: np.ndarray, v: np.ndarray, t0: int) -> tuple[list[dict], list[tuple]]:
    """Per-channel checks. Returns (findings, gaps) - gaps are grouped across channels by the caller."""
    out: list[dict] = []
    gaps: list[tuple] = []
    if len(v) < MIN_N:
        return out, gaps
    u = f" {unit}" if unit else ""
    dt = np.diff(t)
    med_dt = float(np.median(dt)) if len(dt) else 0.0
    periodic = 0 < med_dt <= 1e9 and np.mean(np.abs(dt - med_dt) <= 0.5 * med_dt) >= 0.8  # not on-demand messages
    holes = np.flatnonzero(dt > max(20 * med_dt, 5e8)) if periodic else np.array([], int)
    # a hole of 20 periods (and >= 0.5 s) in a regular stream is a dropout - unless the stream pauses like that
    # again and again (a message sent in bursts): a pause that repeats at the same length is its rhythm
    rhythm = len(holes) >= 3 and dt[holes].max() <= 1.5 * dt[holes].min()
    for i in [] if rhythm else holes[:5]:
        gaps.append((name, int(t[i]), int(t[i + 1])))
    if not _moving(v):
        return out, gaps
    wraps = _period(v) is not None  # angles wrap and counters roll over: neither clips nor spikes there
    # stuck: longest stretch of identical consecutive values. 0 is a rest state (parked, disarmed), not a fault.
    same = np.diff(v) == 0
    if same.any():
        edges = np.flatnonzero(np.diff(np.r_[0, same.astype(np.int8), 0]))
        starts, ends = edges[::2], edges[1::2]
        k = int(np.argmax(ends - starts))
        a, b = starts[k], ends[k]
        dur = (t[b] - t[a]) / 1e9
        if v[a] != 0 and b - a >= MIN_N and dur >= max(3.0, 30 * med_dt / 1e9):
            gaps.append(("stuck", name, int(t[a]), int(t[b]), float(v[a]), u, b - a))
    # clipping: the same non-zero extreme reached in >= 3 separate episodes
    for side, ext in (("max", v.max()), ("min", v.min())):
        if wraps or ext == 0:
            continue
        at = v == ext
        n_at = int(at.sum())
        episodes = int(np.sum(np.diff(np.r_[0, at.astype(np.int8)]) == 1))
        if episodes >= 3 and n_at >= 10 and n_at / len(v) >= 0.002:
            out.append({"kind": "clipping", "severity": "warning", "channel": name, "score": float(episodes),
                        "t": (t[np.argmax(at)] - t0) / 1e9,
                        "text": f"{name} pinned at its {side} {ext:.6g}{u} in {episodes} separate episodes "
                                f"({n_at} samples): the sensor's range limit or an actuator at its travel stop"})
    # spikes: single samples far outside their neighbours
    if len(v) >= 200 and not wraps:
        resid = v - median_filter(v, size=5, mode="nearest")
        sigma = 1.4826 * float(np.median(np.abs(resid - np.median(resid))))
        if sigma > 0:
            big = np.abs(resid) > 15 * sigma
            n_big = int(big.sum())
            if 0 < n_big <= max(3, len(v) // 1000):
                i = int(np.argmax(np.abs(resid)))
                out.append({"kind": "spikes", "severity": "info", "channel": name, "t": (t[i] - t0) / 1e9,
                            "score": float(abs(resid[i]) / sigma),
                            "text": f"{name}: {n_big} single-sample spike{'s' * (n_big > 1)}, worst {v[i]:.6g}{u} "
                                    f"at t={(t[i] - t0) / 1e9:.2f} s ({abs(resid[i]) / sigma:.0f}x the local noise)"})
    return out, gaps


def group_gaps(gaps: list[tuple], t0: int) -> list[dict]:
    """Channels that stop (or freeze) together are one event (logger overrun, link loss, a sensor not fused),
    not N findings. Gaps: (name, a, b); freezes: ("stuck", name, a, b, value, unit, samples)."""
    out = []
    frozen: dict[tuple, list[tuple]] = defaultdict(list)
    for g in (g for g in gaps if g[0] == "stuck"):
        frozen[(g[2] // 1_000_000_000, g[3] // 1_000_000_000)].append(g)  # same 1 s start + end
    for group in frozen.values():
        _, name, a, b, val, u, n = group[0]
        dur = (b - a) / 1e9
        if len(group) == 1:
            text = f"{name} frozen at {val:.6g}{u} for {dur:.1f} s ({n} samples) while it moves elsewhere in the run"
        else:
            names = [g[1] for g in group]
            text = (f"{len(names)} channels froze together for {dur:.1f} s from t={(a - t0) / 1e9:.1f} s "
                    f"({', '.join(names[:4])}{'...' * (len(names) > 4)}): their source stopped updating")
        out.append({"kind": "stuck", "severity": "warning", "channel": name, "channels": [g[1] for g in group][:50],
                    "t": (a - t0) / 1e9, "score": dur, "text": text})
    by: dict[int, list[tuple]] = defaultdict(list)
    for g in (g for g in gaps if g[0] != "stuck"):
        by[g[1] // 200_000_000].append(g)  # 0.2 s buckets
    for group in by.values():
        names = sorted({g[0] for g in group})
        a, b = min(g[1] for g in group), max(g[2] for g in group)
        dur = (b - a) / 1e9
        more = "..." if len(names) > 4 else ""
        who = names[0] if len(names) == 1 else f"{len(names)} channels ({', '.join(names[:4])}{more})"
        out.append({"kind": "dropout", "severity": "warning" if len(names) > 1 or dur > 2 else "info",
                    "channel": names[0], "channels": names[:50], "t": (a - t0) / 1e9, "score": dur * len(names),
                    "text": f"{who} {'have' if len(names) > 1 else 'has'} no samples for {dur:.2f} s from "
                            f"t={(a - t0) / 1e9:.2f} s"})
    return out


REDUNDANT_R = 0.995  # 1 s means of two copies of one measurement; channels that merely move together stay below


def redundant_pairs(series: dict[str, tuple], t0: int) -> list[tuple[str, str]]:
    """Pairs that measure the same thing (two IMUs, GPS vs estimator altitude, port vs starboard log), recognised
    from values alone: same unit, and over the run's first half their means track each other (r >= REDUNDANT_R) at
    the same scale (spread ratio 0.8-1.25). Judged on the first half so a later parting cannot hide the pair."""
    names = [n for n, s in series.items() if _moving(s[1])]
    if len(names) < 2:
        return []
    half = max(int(max(series[n][0][-1] for n in names) - t0) // 2, 1)
    bins = 600  # ponytail: first half in 600 bins bounds memory on multi-hour runs
    M = np.full((bins, len(names)), np.nan)
    for j, n in enumerate(names):
        t, v, _ = series[n]
        k = ((t - t0) * bins // half).astype(np.int64)
        sel = (k >= 0) & (k < bins)
        cnt = np.bincount(k[sel], minlength=bins)
        with np.errstate(invalid="ignore", divide="ignore"):
            M[:, j] = np.bincount(k[sel], v[sel], bins) / cnt
    with np.errstate(all="ignore"):
        sd, mu = np.nanstd(M, 0), np.nanmean(M, 0)
    ok = (np.isfinite(M).sum(0) >= 30) & (sd > 0)
    Z = np.where(np.isfinite(M), (M - mu) / np.where(sd > 0, sd, 1), 0)[:, ok]
    names, sd = [n for n, o in zip(names, ok, strict=True) if o], sd[ok]
    if len(names) < 2:
        return []
    C = Z.T @ Z / bins
    units = np.array([series[n][2] or "" for n in names])
    ratio = sd[:, None] / sd[None, :]
    C[(units[:, None] != units[None, :]) | (ratio < 0.8) | (ratio > 1.25)] = -1
    np.fill_diagonal(C, -1)
    pairs = set()
    for j, k in enumerate(np.argmax(C, 1)):
        if C[j, k] >= REDUNDANT_R:
            pairs.add(tuple(sorted((names[j], names[k]))))
    return sorted(pairs)


def disagreement(series: dict[str, tuple], t0: int) -> list[dict]:
    """Redundant sensors (found by redundant_pairs, whatever they are called): flag a stretch where they part ways
    beyond their usual offset. A constant offset (mounting, calibration) is normal and not reported."""
    out = []
    for base, name in redundant_pairs(series, t0):
        ta, va, _ = series[base]
        t, v, unit = series[name]
        lo, hi = max(ta[0], t[0]), min(ta[-1], t[-1])
        sel = (ta >= lo) & (ta <= hi)
        if sel.sum() < 200:
            continue
        d = va[sel] - np.interp(ta[sel], t, v)
        per = _period(v) or _period(va)
        in_deg = -180.5 <= min(va.min(), v.min()) and max(va.max(), v.max()) <= 360.5
        if per is None and unit in ("", "deg") and in_deg and (
                max(np.ptp(va), np.ptp(v)) > 300 or abs(np.median(d)) > 180):  # unit-less (.mat) angle pair
            per = 360.0
        if per:  # heading 359 vs 1 is 2 apart (ponytail: interp across a wrap smears one sample; median absorbs it)
            d = (d + per / 2) % per - per / 2
        w = max(25, len(d) // 50)
        roll = median_filter(d, size=w, mode="nearest")
        off = float(np.median(d))
        scale = max(float(np.subtract(*np.percentile(va[sel], [75, 25]))) / 1.349, 1e-9)
        dev = np.abs(roll - off)
        i = int(np.argmax(dev))
        if dev[i] > 0.5 * scale and dev[i] > 4 * float(np.median(dev)) + 1e-12:
            u = f" {unit}" if unit else ""
            tt = ta[sel][i]
            out.append({"kind": "disagree", "severity": "warning", "channel": name, "channels": [base, name],
                        "t": (tt - t0) / 1e9, "score": float(dev[i] / scale),
                        "text": f"{base} and {name} disagree by {abs(roll[i]):.4g}{u} around t={(tt - t0) / 1e9:.1f} s "
                                f"(usual offset {off:.4g}{u}, signal spread {scale:.4g}{u}): one of the redundant "
                                f"sensors is wrong there"})
    return out


def event_findings(events: list[dict], t0: int) -> list[dict]:
    bad = [e for e in events if str(e.get("level", "")).upper() in ("ERROR", "ERR", "CRITICAL", "EMERGENCY",
                                                                     "ALERT", "WARNING", "WARN")]
    by: dict[str, list] = defaultdict(list)
    for e in bad:
        by[e["text"]].append(e)
    out = []
    for text, es in by.items():
        lvl = str(es[0]["level"]).upper()
        out.append({"kind": "event", "severity": "warning" if lvl.startswith("WARN") else "critical",
                    "channel": None, "t": (es[0]["t_ns"] - t0) / 1e9, "score": float(len(es)),
                    "text": f"logged {lvl}: \"{text[:160]}\"" + (f" ({len(es)}x)" if len(es) > 1 else "")})
    return out


def incidents(found: list[dict], events: list[dict], t0: int, window_s: float = 2.0) -> list[dict]:
    """Problems in different channels within the same 2 s are one incident (an impact shows as gyro + accel +
    estimator spikes together). The logged event just before it (<= 60 s) is named as the likely trigger."""
    timed = sorted((f for f in found if f.get("t") is not None and f["kind"] in ("spikes", "disagree", "clipping")),
                   key=lambda f: f["t"])
    out, i = [], 0
    while i < len(timed):
        j = i
        while j + 1 < len(timed) and timed[j + 1]["t"] - timed[i]["t"] <= window_s:
            j += 1
        group = timed[i:j + 1]
        chans = sorted({f["channel"] for f in group})
        if len(chans) >= 3:
            t = group[0]["t"]
            before = [e for e in events if 0 <= t - (e["t_ns"] - t0) / 1e9 <= 60
                      and str(e.get("level", "")).upper() not in ("INFO", "DEBUG")]
            cause = ""
            if before:
                e = before[-1]
                cause = f", {t - (e['t_ns'] - t0) / 1e9:.1f} s after logged \"{e['text'][:80]}\""
            out.append({"kind": "incident", "severity": "critical", "channel": chans[0], "channels": chans[:50],
                        "t": t, "score": float(len(chans)),
                        "text": f"t={t:.1f} s: {len(chans)} channels at once ({', '.join(chans[:5])}"
                                f"{'...' if len(chans) > 5 else ''}){cause}: one event, look for a common cause"})
        i = j + 1
    return out


_ORDER = {"critical": 0, "warning": 1, "info": 2}


def scan(series: dict[str, tuple], events: list[dict], history: list[tuple], t0: int | None = None) -> dict:
    """series: name -> (t_ns, v, unit). history: earlier runs' learned features. t0: the run's start (every time in
    a finding is seconds from it, like the rest of the app). Pure numpy; the runner fetches the data."""
    if t0 is None:
        t0 = min((int(s[0][0]) for s in series.values() if len(s[0])), default=0)
    series = {n: s for n, s in series.items() if len(s[1])}
    found: list[dict] = []
    gaps: list[tuple] = []
    for n, (t, v, unit) in series.items():
        f, g = quality(n, unit, t, v, t0)
        found += f
        gaps += g
    found += group_gaps(gaps, t0)
    found += disagreement(series, t0)
    feats = learned.features(series, t0)
    lr = learned.assess(history, feats)
    found += incidents(found, events, t0) + lr["findings"] + event_findings(events, t0)
    found.sort(key=lambda f: (_ORDER[f["severity"]], -f["score"]))
    return {"findings": found, "features": feats, "learned": lr["learned"]}


# ---------- runner: ClickHouse -> scan -> run.meta ----------

def _feature_key(run_id) -> str:
    return f"features/{run_id}.npz"


def _history(db: Session, run: Run) -> tuple[list[tuple], list[str]]:
    """Earlier runs of the same asset that the engine itself did not flag (a faulty run must not become part of
    'normal'). A new unit with too few runs of its own borrows the fleet's normal: same program and format."""
    base = select(Run).where(Run.id != run.id, Run.status == "ready", Run.t_start_ns.is_not(None),
                             Run.created_at < run.created_at)
    feats: list[tuple] = []
    ids: list[str] = []
    scopes = [base.where(Run.program_id == run.program_id, Run.format == run.format)]
    if run.asset_id:
        scopes.insert(0, base.where(Run.asset_id == run.asset_id))
    for q in scopes:
        for r in db.scalars(q.order_by(Run.created_at.desc()).limit(HISTORY_RUNS * 3)):
            h = (r.meta or {}).get("health") or {}
            if str(r.id) in ids or "learned" not in h or (
                    h["learned"].get("flagged") and not h["learned"].get("accepted_by")):
                continue
            data = storage.get_derived(_feature_key(r.id))
            if data:
                feats.append(learned.from_bytes(data))
                ids.append(str(r.id))
            if len(ids) == HISTORY_RUNS:
                return feats, ids
        if len(ids) >= learned.MIN_HISTORY:
            break
    return feats, ids


def run_scan(db: Session, run: Run) -> dict:
    started = time.perf_counter()
    chans = list(db.scalars(select(Channel).where(Channel.run_id == run.id).order_by(Channel.sample_count)))
    series, used, skipped = {}, 0, 0
    for c in chans:
        if c.sample_count < MIN_N:
            continue
        if used + c.sample_count > SCAN_BUDGET:
            skipped += 1
            continue
        t, v = storage.fetch_channel(run.id, c.id)
        series[c.name] = (t, v, c.unit)
        used += len(v)
    history, hist_ids = _history(db, run)
    res = scan(series, (run.meta or {}).get("events", []), history, run.t_start_ns)
    scope = Run.asset_id == run.asset_id if run.asset_id else and_(Run.program_id == run.program_id,
                                                                    Run.format == run.format)
    recent = db.scalars(select(Run).where(scope, Run.id != run.id, Run.created_at < run.created_at)
                        .order_by(Run.created_at.desc()).limit(HISTORY_RUNS))
    past = [learned.signature(((r.meta or {}).get("health") or {}).get("findings", [])) for r in recent]
    learned.mark_recurring(res["findings"], past)
    storage.put_derived(_feature_key(run.id), learned.to_bytes(res["features"]))
    flagged = any(f["kind"] == "learned" and f["severity"] != "info" for f in res["findings"])
    summary = {"findings": res["findings"][:200], "total": len(res["findings"]), "channels": len(series),
               "skipped_channels": skipped, "baseline_runs": hist_ids,
               "basis": "asset" if run.asset_id else "program+format",
               "learned": {**res["learned"], "flagged": flagged},
               "seconds": round(time.perf_counter() - started, 2)}
    meta = {k: v for k, v in (run.meta or {}).items() if k != "health_stats"}  # old fingerprint format
    run.meta = {**meta, "health": summary}
    return summary


@router.get("/runs/{run_id}/health")
def run_health(run_id: uuid.UUID, rescan: bool = False, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Automatic findings for a run (computed after ingest; rescan=true recomputes against today's history)."""
    r: Run = _run(db, c, run_id)[0]
    h = (r.meta or {}).get("health")
    if (h is None or rescan) and r.status == "ready":
        h = run_scan(db, r)
        db.commit()
    return {"run_id": str(r.id), **(h or {"findings": [], "total": 0})}


@router.post("/runs/{run_id}/health/normal")
def mark_normal(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """An engineer confirms a flagged run was healthy (new site, new payload, new conditions): it joins this asset's
    learned normal for every later run. How the engine learns a new normal without anyone writing a rule."""
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    h = (r.meta or {}).get("health")
    if not h or "learned" not in h:
        raise HTTPException(409, "run has not been scanned yet")
    h = {**h, "learned": {**h["learned"], "accepted_by": c.user.email or c.user.sub}}
    r.meta = {**r.meta, "health": h}
    c.audit(db, "run.health.normal", "run", r.id)
    db.commit()
    return {"run_id": str(r.id), "learned": h["learned"]}
