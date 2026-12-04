"""Run health: what an experienced test engineer looks for in a new recording, done automatically on every ingest.

Explainable checks only (every finding names its channel, time and the numbers behind it), for any data source:
  baseline   - a channel's level / spread / noise outside everything this asset (or this program's runs of the same
               format) did before: a chipped propeller raises VIBE p95 above every healthy flight of that airframe
  disagree   - redundant sensors (IMU vs IMU[1], GPS vs GPS[1], EKF cores) that diverge for a while
  dropout    - samples missing mid-run; channels that drop out together are one finding (logger / link loss)
  stuck      - a normally moving signal frozen at one value
  clipping   - a moving signal repeatedly pinned at the same extreme (sensor or actuator saturation)
  spikes     - isolated single-sample outliers
  events     - errors / warnings the vehicle logged itself
The language model explains these; it does not invent them.
"""

import re
import time
import uuid
from collections import defaultdict

import numpy as np
from fastapi import APIRouter, Depends
from scipy.ndimage import median_filter
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .access import _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Channel, Run

router = APIRouter()

MIN_N = 50  # fewer samples than this: no statistics worth stating
SCAN_BUDGET = 60_000_000  # ponytail: samples fetched per scan; past it, the largest channels are skipped (noted)
HISTORY_RUNS = 10
_SKIP = re.compile(r"(timestamp|time_?usec|time_?boot|time_?ms|timeus|timems|uptime|_count\b|counter|\.seq$|"
                   r"lineno|\.time$|\bstak|\.sec$|\.nsec$|\.week$|\.gms$|\.gwk$|"
                   r"param|request|mission_|command_|fmt|\bmult\.|\bunit\.|"  # on-demand / bookkeeping messages
                   r"\bxky\d)", re.I)  # ArduPilot GSF yaw hypotheses: meant to differ from each other
_INSTANCE = re.compile(r"^(.*?)\[(\d+)\](\..+)?$")  # IMU[1].AccX -> ("IMU", "1", ".AccX")


_ANGLE = re.compile(r"(yaw|heading|hdg|crs|cog|course|bearing|direction|azimuth|\.lon|\.lng|longitude|track)", re.I)
_WRAP = {"deg": 360.0, "°": 360.0, "degrees": 360.0, "cdeg": 36000.0, "rad": 2 * np.pi}


def _period(name: str, unit: str, v: np.ndarray) -> float | None:
    """Full turn of an angle channel (heading 359 -> 0 is a step of 1, not 359), else None."""
    if not _ANGLE.search(name):
        return None
    if unit in _WRAP:
        return _WRAP[unit]
    span = float(v.max() - v.min()) if len(v) else 0.0
    return 360.0 if 300 < span <= 360.5 else 2 * np.pi if 5.5 < span <= 6.3 else None


def _f(x) -> float:
    return float(round(float(x), 6))


def channel_stats(t: np.ndarray, v: np.ndarray) -> dict:
    """The fingerprint compared across runs. noise = std of sample-to-sample change / sqrt(2)."""
    p05, p50, p95 = np.percentile(v, [5, 50, 95])
    return {"n": int(len(v)), "p05": _f(p05), "p50": _f(p50), "p95": _f(p95),
            "noise": _f(np.std(np.diff(v)) / np.sqrt(2)) if len(v) > 2 else 0.0}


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
    if periodic:  # a hole of 20 periods (and >= 0.5 s) in a regular stream is a dropout
        for i in np.flatnonzero(dt > max(20 * med_dt, 5e8))[:5]:
            gaps.append((name, int(t[i]), int(t[i + 1])))
    if not _moving(v):
        return out, gaps
    angle = _period(name, unit, v) is not None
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
    # clipping: the same non-zero extreme reached in >= 3 separate episodes (angles wrap, they don't clip)
    for side, ext in (("max", v.max()), ("min", v.min())):
        if angle or ext == 0:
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
    if len(v) >= 200 and not angle:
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


def disagreement(series: dict[str, tuple], t0: int) -> list[dict]:
    """Redundant instances of the same measurement (X.f vs X[i].f): flag a stretch where they part ways
    beyond their usual offset. A constant offset (mounting, calibration) is normal and not reported."""
    out = []
    for name, (t, v, unit) in series.items():
        m = _INSTANCE.match(name)
        if not m:
            continue
        base = m.group(1) + (m.group(3) or "")
        if base not in series:
            continue
        ta, va, _ = series[base]
        if not (_moving(va) and _moving(v)):
            continue
        lo, hi = max(ta[0], t[0]), min(ta[-1], t[-1])
        sel = (ta >= lo) & (ta <= hi)
        if sel.sum() < 200:
            continue
        d = va[sel] - np.interp(ta[sel], t, v)
        per = _period(name, unit, v)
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


# Health indicators: signals that should look the same in every healthy run whatever was flown / driven / fired.
# Attitude, position, speed, throttle depend on the manoeuvre and are NOT compared (with 600 channels x 3 metrics,
# comparing everything flags dozens of channels in every healthy flight - measured on UAV-FD).
HEALTH = re.compile(
    r"(vibe|vibration|clip|"                                     # airframe / mount vibration
    r"temp|\.tmp|heat|"                                          # thermal
    r"err|fail|fault|drop|\.dp$|lost|overrun|underrun|"            # error / dropped-message counters
    r"innov|test_ratio|xkf4\.s[vphm]|xkf4\.(errs|fs|ts|ss)|"       # EKF innovations / test ratios / fault status
    r"rms|ctrl\.|"                                               # control loop tracking error (ArduPilot CTRL)
    r"hdop|vdop|eph|epv|\.nsats|satellites|"                     # GNSS quality
    r"rssi|remrssi|noise|"                                       # radio link
    r"vcc|vservo|voltage_?ripple)", re.I)


_LOWER_WORSE = re.compile(r"(nsats|satellites|rssi)", re.I)


def baseline(stats: dict[str, dict], history: list[dict[str, dict]], units: dict[str, str]) -> list[dict]:
    """Each health indicator's fingerprint vs the same channel in earlier runs of this asset. Needs >= 2 earlier
    runs. Flagged when outside the whole historical range by more than that range's width (and by >= 15 %)."""
    out = []
    for name, s in stats.items():
        hist = [h[name] for h in history if name in h]
        if len(hist) < 2 or _SKIP.search(name) or not HEALTH.search(name):
            continue
        # Only the worse direction counts: higher vibration / temperature / error, fewer satellites / weaker RSSI.
        # Not the 5th percentile: it is the idle level and moves with how long the vehicle sat before the test.
        lower_worse = bool(_LOWER_WORSE.search(name))
        for key, label in (("p05", "5th percentile"),) if lower_worse else (("p95", "95th percentile"),
                                                                             ("noise", "noise")):
            h = np.array([x[key] for x in hist], dtype=float)
            x = s[key]
            hi, lo = h.max(), h.min()
            width = max(hi - lo, 0.02 * max(abs(hi), abs(lo), abs(x)), 1e-9)  # constant history: 2 % of the value
            above, below = (x - hi) / width, (lo - x) / width
            if lower_worse:
                above = -1.0
            else:
                below = -1.0
            rel = abs(x - (hi if above > 0 else lo)) / max(abs(hi), abs(lo), abs(x), 1e-9)
            if max(above, below) > 1.0 and rel >= 0.15:
                u = f" {units.get(name, '')}" if units.get(name) else ""
                verb = "above" if above > 0 else "below"
                out.append({"kind": "baseline", "severity": "warning", "channel": name, "t": None,
                            "score": float(min(max(above, below), 50.0)),
                            "text": f"{name} {label} {x:.4g}{u} is {verb} every one of the {len(hist)} earlier runs "
                                    f"({lo:.4g}-{hi:.4g}{u})"})
    return out


def baseline_groups(per_channel: list[dict]) -> list[dict]:
    """One finding per subsystem (VIBE, XKF4, ESC[2]...). Several channels of one subsystem outside their history at
    once is the strongest evidence a run has: critical, ranked above single-channel oddities."""
    fam: dict[str, list[dict]] = defaultdict(list)
    for f in per_channel:
        fam[f["channel"].split(".")[0]].append(f)
    out = []
    for name, fs in fam.items():
        fs.sort(key=lambda f: -f["score"])
        chans = sorted({f["channel"] for f in fs})
        out.append({"kind": "baseline", "severity": "critical" if len(chans) >= 2 else "warning",
                    "channel": fs[0]["channel"], "channels": chans, "t": None,
                    "score": float(sum(f["score"] for f in fs)),
                    "text": f"{name}: {len(chans)} channel{'s' * (len(chans) > 1)} outside every earlier run - "
                            + "; ".join(f["text"] for f in fs[:3]) + ("; ..." if len(fs) > 3 else "")})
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
            imu = sum(bool(re.search(r"gyr|acc|imu", c, re.I)) for c in chans)
            what = "consistent with an impact / hard landing or a mechanical shock" if imu >= 2 else \
                "several signals misbehaving at once: look for one common cause"
            out.append({"kind": "incident", "severity": "critical", "channel": chans[0], "channels": chans[:50],
                        "t": t, "score": float(len(chans)),
                        "text": f"t={t:.1f} s: {len(chans)} channels at once ({', '.join(chans[:5])}"
                                f"{'...' if len(chans) > 5 else ''}){cause} - {what}"})
        i = j + 1
    return out


# Subsystems out of their history together -> what it usually means and what to inspect (explainable rules).
_SUBSYS = (("vibration", r"^vibe|vibration"), ("control error", r"^ctrl|^pid|rms|^att\.err|^rate\."),
           ("estimator", r"^xkf|^nkf|estimator|innov|test_ratio"), ("thermal", r"temp|heat"),
           ("gnss", r"^gp[sa]|hdop|nsats|satellites|eph"), ("radio", r"^rad|rssi"), ("power", r"volt|curr|batt"))
_DIAG = (({"vibration", "control error"}, "airframe vibration and control-tracking error are both above every earlier "
          "run: suspect propeller or motor damage / imbalance - inspect props, motors and mounts before the next "
          "flight"),
         ({"vibration"}, "vibration above every earlier run: check propellers, motor bearings and the "
          "flight-controller mount"),
         ({"estimator", "gnss"}, "estimator and GNSS quality both worse than before: check GNSS antenna / "
          "interference"),
         ({"thermal"}, "temperatures above every earlier run: check cooling, load and ambient conditions"),
         ({"radio"}, "radio link worse than every earlier run: check antennas and range"))


def diagnose(groups: list[dict]) -> list[dict]:
    subs: dict[str, list[str]] = defaultdict(list)
    for g in groups:
        if g["severity"] != "critical":  # one odd channel is not a subsystem-level change
            continue
        for c in g["channels"]:
            for s, pat in _SUBSYS:
                if re.search(pat, c, re.I):
                    subs[s].append(c)
    for need, text in _DIAG:
        if need <= set(subs):
            ev = sorted({c for s in need for c in subs[s]})
            return [{"kind": "diagnosis", "severity": "critical", "channel": ev[0], "channels": ev[:50], "t": None,
                     "score": 1e6, "text": f"{text} (evidence: {', '.join(ev[:6])}{'...' if len(ev) > 6 else ''})"}]
    return []


_ORDER = {"critical": 0, "warning": 1, "info": 2}


def scan(series: dict[str, tuple], events: list[dict], history: list[dict[str, dict]], t0: int | None = None) -> dict:
    """series: name -> (t_ns, v, unit). history: earlier runs' `stats`. t0: the run's start (every time in a finding
    is seconds from it, like the rest of the app). Pure numpy; the runner fetches the data."""
    if t0 is None:
        t0 = min((int(s[0][0]) for s in series.values() if len(s[0])), default=0)
    series = {n: s for n, s in series.items() if len(s[1]) and not _SKIP.search(n)}
    stats = {n: channel_stats(t, v) for n, (t, v, _) in series.items() if len(v) >= MIN_N}
    found: list[dict] = []
    gaps: list[tuple] = []
    for n, (t, v, unit) in series.items():
        f, g = quality(n, unit, t, v, t0)
        found += f
        gaps += g
    found += group_gaps(gaps, t0)
    found += disagreement(series, t0)
    groups = baseline_groups(baseline(stats, history, {n: s[2] for n, s in series.items()}))
    found += incidents(found, events, t0) + diagnose(groups) + groups + event_findings(events, t0)
    found.sort(key=lambda f: (_ORDER[f["severity"]], -f["score"]))
    return {"findings": found, "stats": stats}


# ---------- runner: ClickHouse -> scan -> run.meta ----------

def _history(db: Session, run: Run) -> tuple[list[dict], list[str]]:
    """Earlier scanned runs of the same asset; without an asset, of the same program and format."""
    q = select(Run).where(Run.id != run.id, Run.status == "ready", Run.t_start_ns.is_not(None),
                          Run.created_at < run.created_at)
    q = q.where(Run.asset_id == run.asset_id) if run.asset_id else q.where(
        Run.program_id == run.program_id, Run.format == run.format)
    prev = [r for r in db.scalars(q.order_by(Run.created_at.desc()).limit(HISTORY_RUNS * 3))
            if (r.meta or {}).get("health_stats")][:HISTORY_RUNS]
    return [r.meta["health_stats"] for r in prev], [str(r.id) for r in prev]


def run_scan(db: Session, run: Run) -> dict:
    started = time.perf_counter()
    chans = list(db.scalars(select(Channel).where(Channel.run_id == run.id).order_by(Channel.sample_count)))
    series, used, skipped = {}, 0, 0
    for c in chans:
        if _SKIP.search(c.name) or c.sample_count < MIN_N:
            continue
        if used + c.sample_count > SCAN_BUDGET:
            skipped += 1
            continue
        t, v = storage.fetch_channel(run.id, c.id)
        series[c.name] = (t, v, c.unit)
        used += len(v)
    history, hist_ids = _history(db, run)
    res = scan(series, (run.meta or {}).get("events", []), history, run.t_start_ns)
    summary = {"findings": res["findings"][:200], "total": len(res["findings"]), "channels": len(series),
               "skipped_channels": skipped, "baseline_runs": hist_ids,
               "basis": "asset" if run.asset_id else "program+format",
               "seconds": round(time.perf_counter() - started, 2)}
    run.meta = {**(run.meta or {}), "health": summary, "health_stats": res["stats"]}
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
