"""Static Fire (P3): thrust / chamber-pressure analysis of a motor firing, motor-to-motor compare, standard report.

Definitions (NAR/TRA motor testing practice): thrust is tared to the pre-fire baseline; burn (action) time runs from
the first to the last crossing of `threshold` × peak thrust; total impulse integrates the whole positive thrust
curve; average thrust = total impulse / burn time; impulse class A = ≤ 2.5 N·s, each next letter doubles.
A separate pressure logger is aligned to the thrust log by its own ignition rise (DAQs rarely share a clock)."""

import html
import math
import uuid

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .access import _deny_external, _program, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Channel, Run

router = APIRouter()
G0 = 9.80665
THRUST_HINT = ("thrust", "load", "force", "lc")
PRESSURE_HINT = ("press", "chamber", "pc")
THRUST_UNITS = {"N": 1.0, "kN": 1000.0, "lbf": 4.4482216, "kgf": G0}  # case matters: "kn" is knots
PRESSURE_UNITS = {"bar", "psi", "pa", "kpa", "mpa", "atm"}


def pick(chans: list[Channel], hints: tuple[str, ...], units) -> Channel | None:
    score = [(c, (c.unit in units or c.unit.lower() in units) * 2 + any(h in c.name.lower() for h in hints))
             for c in chans]
    best = max(score, key=lambda x: (x[1], x[0].sample_count), default=(None, 0))
    return best[0] if best[1] else None


def _edges(f: np.ndarray, level: float) -> tuple[int, int] | None:
    above = np.flatnonzero(f >= level)
    return (int(above[0]), int(above[-1])) if len(above) else None


def _around(t: np.ndarray, f: np.ndarray, i: int, level: float, gap_s: float = 0.25) -> tuple[int, int]:
    """Contiguous span ≥ level around index i; dips shorter than gap_s don't end it. Isolated spikes elsewhere in the
    log (a bumped stand, an igniter check) are not part of the burn."""
    a = b = i
    while a > 0 and (f[a - 1] >= level or np.any(f[np.searchsorted(t, t[a] - gap_s):a] >= level)):
        a -= 1
    while b < len(f) - 1 and (f[b + 1] >= level or np.any(f[b + 1:np.searchsorted(t, t[b] + gap_s) + 1] >= level)):
        b += 1
    while f[a] < level:
        a += 1
    while f[b] < level:
        b -= 1
    return a, b


def burn(t: np.ndarray, f: np.ndarray, threshold: float = 0.05) -> dict:
    """t in s, f thrust (N). Tare, burn window, impulse, average / peak thrust."""
    if len(f) < 3:
        raise ValueError("too few thrust samples")
    p0 = int(np.argmax(f))
    i_ign = _around(t, f, p0, f[p0] * 0.5)[0]  # rough ignition: start of the main thrust hump
    pre = f[: max(0, np.searchsorted(t, t[i_ign] - 0.5))]  # baseline: the stand at rest before ignition
    base = float(np.median(pre)) if len(pre) >= 20 else 0.0
    ft = f - base
    peak_i = int(np.argmax(ft))
    peak = float(ft[peak_i])
    if peak <= 0:
        raise ValueError("no thrust above the baseline")
    i0, i1 = _around(t, ft, peak_i, threshold * peak)
    a, b = i0, i1  # whole positive curve around the burn for the impulse
    while a > 0 and ft[a - 1] > 0:
        a -= 1
    while b < len(ft) - 1 and ft[b + 1] > 0:
        b += 1
    seg_t, seg_f = t[a:b + 1], np.clip(ft[a:b + 1], 0, None)
    impulse = float(np.sum((seg_f[1:] + seg_f[:-1]) * np.diff(seg_t)) / 2)
    burn_s = float(t[i1] - t[i0])
    tail = ft[np.searchsorted(t, t[i1] + 0.5):np.searchsorted(t, t[i1] + 3.0)]  # 0.5–3 s after burnout
    return {"t_ignition_s": float(t[i0]), "t_burnout_s": float(t[i1]), "burn_time_s": burn_s,
            "total_impulse_ns": impulse, "avg_thrust_n": impulse / burn_s if burn_s > 0 else None,
            "peak_thrust_n": peak, "time_to_peak_s": float(t[peak_i] - t[i0]), "baseline_n": base,
            "end_residual_pct": float(100 * np.median(tail) / peak) if len(tail) else 0.0, "_tared": ft}


def motor_class(impulse_ns: float, avg_n: float | None) -> str:
    """'I284'-style designation with the fraction of the class, e.g. '68% I'."""
    if impulse_ns <= 0:
        return "—"
    n = max(0, math.ceil(math.log2(impulse_ns / 2.5)))
    letter = chr(ord("A") + n) if n < 26 else "?"
    lo = 0 if n == 0 else 2.5 * 2 ** (n - 1)
    pct = round(100 * (impulse_ns - lo) / (2.5 * 2 ** n - lo))
    return f"{pct}% {letter}{round(avg_n) if avg_n else ''}"


def psd(t: np.ndarray, f: np.ndarray, nperseg: int = 256) -> dict | None:
    """Welch PSD (Hann, 50 % overlap) of the detrended burn segment, resampled to its median rate."""
    if len(t) < 64:
        return None
    dt = float(np.median(np.diff(t)))
    if dt <= 0:
        return None
    fs = 1 / dt
    tu = np.arange(t[0], t[-1], dt)
    x = np.interp(tu, t, f)
    k = max(3, int(fs / 2) | 1)  # remove the slow thrust-curve shape (≈0.5 s window): keep oscillation only
    x = x - np.convolve(x, np.ones(k) / k, mode="same")
    n = min(nperseg, len(x))
    if n < 32:
        return None
    w = np.hanning(n)
    segs = [x[i:i + n] * w for i in range(0, len(x) - n + 1, n // 2)]
    p = np.mean([np.abs(np.fft.rfft(s)) ** 2 for s in segs], axis=0) / (fs * np.sum(w ** 2))
    p[1:-1] *= 2
    freqs = np.fft.rfftfreq(n, dt)
    band = freqs >= 2.0  # ringing lives above the curve's own shape
    dom = float(freqs[band][np.argmax(p[band])]) if band.any() else None
    rms = float(np.sqrt(np.mean(x[k:-k] ** 2))) if len(x) > 2 * k else float(np.sqrt(np.mean(x ** 2)))
    return {"fs_hz": fs, "f": freqs.tolist(), "p": p.tolist(), "dominant_hz": dom, "oscillation_rms": rms}


def _thin(t: np.ndarray, v: np.ndarray, n: int = 2000) -> dict:
    if len(t) > n:  # min/max per bucket keeps spikes
        idx = np.linspace(0, len(t), n // 2 + 1).astype(int)
        tt, vv = [], []
        for a, b in zip(idx[:-1], idx[1:], strict=False):
            if b > a:
                j0, j1 = a + int(np.argmin(v[a:b])), a + int(np.argmax(v[a:b]))
                for j in sorted({j0, j1}):
                    tt.append(t[j])
                    vv.append(v[j])
        t, v = np.array(tt), np.array(vv)
    return {"t": t.tolist(), "v": v.tolist()}


def _window(t: np.ndarray, v: np.ndarray, burn_s: float) -> dict:
    """The firing ± half a burn (≥ 1 s) at full resolution, thinned only if still large: a 4 s burn inside a
    200 s log must not be squeezed into a handful of points."""
    pad = max(1.0, burn_s / 2)
    keep = (t >= -pad) & (t <= burn_s + pad)
    return _thin(t[keep], v[keep])


def _series(db: Session, run: Run, name: str | None, hints, units) -> tuple[Channel, np.ndarray, np.ndarray]:
    chans = list(db.scalars(select(Channel).where(Channel.run_id == run.id)))
    c = next((x for x in chans if x.name == name), None) if name else pick(chans, hints, units)
    if c is None:
        raise HTTPException(404, f"no {'channel ' + name if name else 'thrust/pressure channel'} in {run.name}")
    t_ns, v = storage.fetch_channel(run.id, c.id)
    return c, (t_ns - (run.t_start_ns or int(t_ns[0]))) / 1e9, v


def analyze_run(db: Session, run: Run, thrust: str | None = None, threshold: float = 0.05,
                propellant_kg: float | None = None, pressure: str | None = None, pressure_run: Run | None = None,
                ringing_pct: float = 5.0) -> dict:
    if run.status != "ready":
        raise HTTPException(409, "run is not ready yet")
    tc, t, f = _series(db, run, thrust, THRUST_HINT, THRUST_UNITS)
    f = f * THRUST_UNITS.get(tc.unit, 1.0)  # report in N
    try:
        b = burn(t, f, threshold)
    except ValueError as e:
        raise HTTPException(422, f"{tc.name}: {e}") from None
    ft = b.pop("_tared")
    info = (run.meta or {}).get("info", {})
    m_prop = propellant_kg if propellant_kg else float(info["propellant_kg"]) if info.get("propellant_kg") else None
    b["propellant_kg"] = m_prop
    b["isp_s"] = b["total_impulse_ns"] / (m_prop * G0) if m_prop else None
    b["motor_class"] = motor_class(b["total_impulse_ns"], b["avg_thrust_n"])
    t_ign = b["t_ignition_s"]
    win = (t >= t_ign) & (t <= b["t_burnout_s"])
    spec = psd(t[win], ft[win])
    out = {"run_id": run.id, "run": run.name, "sha256": run.sha256, "thrust_channel": tc.name, "unit": "N",
           "threshold": threshold, "metrics": b, "psd": spec, "pressure": None,
           "curve": _window(t - t_ign, ft, b["burn_time_s"])}
    # pressure: same run, or a separate logger aligned at its own ignition rise
    prun = pressure_run or run
    try:
        pc, pt, pv = _series(db, prun, pressure, PRESSURE_HINT, PRESSURE_UNITS)
    except HTTPException:
        pc = None
    if pc is not None:
        lo = float(np.median(pv[: max(1, len(pv) // 10)]))
        e = _edges(pv - lo, threshold * (float(np.max(pv)) - lo))
        shift = (pt[e[0]] if e else 0.0) if prun.id != run.id else t_ign  # pressure-ignition → t=0
        rel = pt - shift
        burnwin = (rel >= 0) & (rel <= b["burn_time_s"])
        out["pressure"] = {"channel": pc.name, "unit": pc.unit, "run_id": prun.id, "run": prun.name,
                           "aligned_by": "same clock" if prun.id == run.id else "ignition rise",
                           "peak": float(np.max(pv[burnwin])) if burnwin.any() else None,
                           "avg": float(np.mean(pv[burnwin])) if burnwin.any() else None,
                           "curve": _window(rel, pv, b["burn_time_s"])}
    osc = spec and spec["oscillation_rms"] / (b["avg_thrust_n"] or 1) * 100
    out["checks"] = [
        {"name": "Burn detected", "passed": True,
         "detail": f"{b['burn_time_s']:.3f} s above {threshold:.0%} of peak"},
        {"name": "Thrust returns to baseline (no hang-fire / chuffing)", "passed": abs(b["end_residual_pct"]) < 5,
         "detail": f"after burnout {b['end_residual_pct']:.1f} % of peak"},
        {"name": f"Ringing below {ringing_pct:g} % of average thrust",
         "passed": None if osc is None else bool(osc < ringing_pct),
         "detail": "not enough samples for a spectrum" if osc is None else
         f"oscillation {osc:.1f} % RMS, dominant {spec['dominant_hz']:.1f} Hz (fs {spec['fs_hz']:.0f} Hz)"},
    ]
    return out


@router.get("/runs/{run_id}/static-fire")
def static_fire(run_id: uuid.UUID, thrust: str | None = None, pressure: str | None = None,
                pressure_run: uuid.UUID | None = None, threshold: float = Query(0.05, gt=0, lt=1),
                propellant_kg: float | None = Query(None, gt=0), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    pr = _run(db, c, pressure_run)[0] if pressure_run else None
    return analyze_run(db, r, thrust, threshold, propellant_kg, pressure, pr)


@router.get("/programs/{program_id}/static-fire/compare")
def compare(program_id: uuid.UUID, runs: str, threshold: float = Query(0.05, gt=0, lt=1), c: Ctx = Depends(ctx),
            db: Session = Depends(get_db)):
    """Motor-to-motor: every run's tared thrust curve from its own ignition, with metrics."""
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    ids = [uuid.UUID(x) for x in runs.split(",") if x][:8]
    out = []
    for rid in ids:
        r = db.scalar(select(Run).where(Run.id == rid, Run.program_id == p.id))
        if r is None:
            raise HTTPException(404, "run not found in this program")
        a = analyze_run(db, r, threshold=threshold)
        out.append({k: a[k] for k in ("run_id", "run", "sha256", "metrics", "curve", "checks")})
    return out


@router.get("/runs/{run_id}/static-fire/report", response_class=HTMLResponse)
def report(run_id: uuid.UUID, pressure_run: uuid.UUID | None = None, threshold: float = Query(0.05, gt=0, lt=1),
           propellant_kg: float | None = Query(None, gt=0), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Standard static-fire report (print → PDF): metrics, thrust/pressure curves, checks, raw-file SHA-256."""
    r, _ = _run(db, c, run_id)
    pr = _run(db, c, pressure_run)[0] if pressure_run else None
    a = analyze_run(db, r, None, threshold, propellant_kg, None, pr)
    m, e = a["metrics"], html.escape

    def svg(curve, color, label, unit):
        t, v = np.array(curve["t"]), np.array(curve["v"])
        keep = (t >= -0.2 * m["burn_time_s"]) & (t <= 1.3 * m["burn_time_s"])
        t, v = t[keep], v[keep]
        if not len(t):
            return ""
        x = 40 + 600 * (t - t.min()) / max(1e-9, t.max() - t.min())
        y = 200 - 180 * (v - min(0, v.min())) / max(1e-9, v.max() - min(0, v.min()))
        pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in zip(x, y, strict=False))
        return (f'<svg viewBox="0 0 660 220" width="660"><text x="40" y="12" font-size="11">{e(label)} [{e(unit)}] '
                f'· max {v.max():.4g}</text><polyline fill="none" stroke="{color}" stroke-width="1.3" points="{pts}"/>'
                f'<line x1="40" y1="200" x2="640" y2="200" stroke="#999"/><text x="40" y="215" font-size="10">'
                f'{t.min():.2f} s</text><text x="600" y="215" font-size="10">{t.max():.2f} s</text></svg>')

    rows = [("Motor class", m["motor_class"]), ("Total impulse", f"{m['total_impulse_ns']:.1f} N·s"),
            ("Burn time", f"{m['burn_time_s']:.3f} s"), ("Average thrust", f"{m['avg_thrust_n']:.1f} N"),
            ("Peak thrust", f"{m['peak_thrust_n']:.1f} N"), ("Time to peak", f"{m['time_to_peak_s']:.3f} s"),
            ("Specific impulse", f"{m['isp_s']:.1f} s" if m["isp_s"] else "— (propellant mass not given)"),
            ("Baseline (tare)", f"{m['baseline_n']:.2f} N")]
    if a["pressure"]:
        pz = a["pressure"]
        rows += [("Peak chamber pressure", f"{pz['peak']:.3f} {pz['unit']}" if pz["peak"] is not None else "—"),
                 ("Average chamber pressure", f"{pz['avg']:.3f} {pz['unit']}" if pz["avg"] is not None else "—"),
                 ("Pressure source", f"{pz['run']} · {pz['channel']} · aligned by {pz['aligned_by']}")]
    checks = "".join(f"<tr><td>{'PASS' if k['passed'] else 'FAIL' if k['passed'] is False else 'N/A'}</td>"
                     f"<td>{e(k['name'])}</td><td>{e(k['detail'])}</td></tr>" for k in a["checks"])
    c.audit(db, "staticfire.report", "run", r.id)
    db.commit()
    return f"""<!doctype html><meta charset=utf-8><title>Static fire report · {e(r.name)}</title>
<style>body{{font:12px system-ui,sans-serif;margin:24px;color:#111}}table{{border-collapse:collapse;margin:8px 0 16px}}
td,th{{border:1px solid #bbb;padding:5px 8px;text-align:left}}
.mono{{font:10px ui-monospace,monospace;color:#555}}</style>
<h1>Static fire report</h1><p><b>{e(r.name)}</b> · thrust channel {e(a['thrust_channel'])} · burn threshold
{threshold:.0%} of peak · by {e(c.user.email)}</p>
<table>{''.join(f'<tr><th>{e(k)}</th><td>{e(v)}</td></tr>' for k, v in rows)}</table>
{svg(a['curve'], '#257de0', 'Thrust (tared, t = 0 at ignition)', 'N')}
{svg(a['pressure']['curve'], '#f47230', 'Chamber pressure', a['pressure']['unit']) if a['pressure'] else ''}
<h2>Checks</h2><table><tr><th>Result</th><th>Check</th><th>Detail</th></tr>{checks}</table>
<p class=mono>Source file {e(r.filename)} · sha256 {r.sha256} (immutable raw upload; re-hash to verify)</p>"""
