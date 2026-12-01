"""Limit checks on one channel's samples. Pure numpy: exact over every sample, no downsampling."""

import operator
from typing import NamedTuple

import numpy as np

KINDS = ("min", "max", "range", "rate", "duration")
OPS = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, ">=": operator.ge, "<": operator.lt,
       "<=": operator.le}
RATE_WINDOW_SAMPLES = 10  # default rate window: 10 median sample intervals (noise falls by about sqrt(10))
GAP_FACTOR = 5  # ponytail: a step > 5 median intervals is a dropout; make it per-limit if a site needs another


class Verdict(NamedTuple):
    passed: bool | None  # None = nothing to judge (no samples in the evaluation window)
    observed: float | None
    detail: str
    t0_ns: int | None  # first violation window (absolute ns), None if passed
    t1_ns: int | None


def window_mask(t_ns: np.ndarray, cond_t: np.ndarray, cond_v: np.ndarray, op: str, value: float) -> np.ndarray:
    """Samples at t_ns where `cond <op> value` holds; the condition channel is held at its last value."""
    idx = np.searchsorted(cond_t, t_ns, side="right") - 1
    held = cond_v[np.clip(idx, 0, None)]
    return (idx >= 0) & OPS[op](held, value)


def _first_window(t: np.ndarray, bad: np.ndarray) -> tuple[int | None, int | None]:
    idx = np.flatnonzero(bad)
    if not len(idx):
        return None, None
    start = idx[0]
    ok_after = np.flatnonzero(~bad[start:])
    end = start + (ok_after[0] - 1 if len(ok_after) else len(bad) - start - 1)
    return int(t[start]), int(t[end])


def _longest_true_run(t: np.ndarray, mask: np.ndarray) -> tuple[float, int | None, int | None]:
    """Longest continuous stretch where mask is True, in seconds (first sample → last sample of the stretch).

    A data dropout (a step longer than GAP_FACTOR median intervals) ends a stretch: no data is not "still above".
    """
    if not mask.any():
        return 0.0, None, None
    dt = np.diff(t)
    pos = dt[dt > 0]
    gap = dt > GAP_FACTOR * np.median(pos) if len(pos) else np.zeros(len(dt), bool)
    cont = mask[:-1] & mask[1:] & ~gap  # sample i and i+1 belong to the same stretch
    starts = np.flatnonzero(mask & ~np.concatenate([[False], cont]))
    ends = np.flatnonzero(mask & ~np.concatenate([cont, [False]]))
    durs = (t[ends] - t[starts]) / 1e9
    k = int(np.argmax(durs))
    return float(durs[k]), int(t[starts[k]]), int(t[ends[k]])


def _rate(t_ns: np.ndarray, v: np.ndarray, hi: float, window_s: float | None, win: np.ndarray | None) -> Verdict:
    """Slope between the means of two adjacent windows [t, t+w) and [t+w, t+2w), for every start sample.

    Raw sample-to-sample slope turns sensor noise at 10-100 kHz into huge rates; averaging over w removes it.
    """
    ts = (t_ns - t_ns[0]) / 1e9
    if window_s is None:
        dt = np.diff(ts)
        dt = dt[dt > 0]
        window_s = float(np.median(dt)) * RATE_WINDOW_SAMPLES if len(dt) else 0.0
    w = window_s
    if w <= 0:
        return Verdict(None, None, "rate: no time step in this channel", None, None)
    n = len(v)
    a = np.arange(n)
    b = np.searchsorted(ts, ts + w, side="left")
    c = np.searchsorted(ts, ts + 2 * w, side="left")
    ok = (b > a) & (c > b) & (ts + 2 * w <= ts[-1] + 1e-12)
    if win is not None:
        cw = np.concatenate([[0], np.cumsum(win)])
        ok &= (cw[c] - cw[a]) == (c - a)  # both windows entirely inside the evaluation window
    if not ok.any():
        return Verdict(None, None, f"rate: fewer than two {w * 1e3:.3g} ms windows of data", None, None)
    a, b, c = a[ok], b[ok], c[ok]
    cv, ct = np.concatenate([[0.0], np.cumsum(v)]), np.concatenate([[0.0], np.cumsum(ts)])
    m1, m2 = (cv[b] - cv[a]) / (b - a), (cv[c] - cv[b]) / (c - b)
    tm1, tm2 = (ct[b] - ct[a]) / (b - a), (ct[c] - ct[b]) / (c - b)
    rate = np.abs(m2 - m1) / (tm2 - tm1)
    obs = float(rate.max())
    detail = f"max |dv/dt| {obs:.6g}/s over {w * 1e3:.3g} ms windows (limit ≤ {hi:g}/s)"
    bad = np.flatnonzero(rate > hi)
    if not len(bad):
        return Verdict(True, obs, detail, None, None)
    first = bad[0]
    gap = np.flatnonzero(np.diff(bad) != 1)  # end of the first contiguous stretch of violating windows
    last = bad[gap[0]] if len(gap) else bad[-1]
    return Verdict(False, obs, detail, int(t_ns[a[first]]), int(t_ns[c[last] - 1]))


def evaluate(kind: str, lo: float | None, hi: float | None, window_s: float | None,
             t_ns: np.ndarray, v: np.ndarray, win: np.ndarray | None = None) -> Verdict:
    """Evaluate one limit. `win` restricts it to samples inside the test point's evaluation window."""
    if win is not None and not win.any():
        return Verdict(None, None, "no samples inside the evaluation window", None, None)
    inside = v if win is None else v[win]
    keep = (lambda bad: bad) if win is None else (lambda bad: bad & win)
    if kind == "min":
        bad = keep(v < lo)
        obs = float(inside.min())
        return Verdict(not bad.any(), obs, f"min {obs:.6g} (limit ≥ {lo:g})", *_first_window(t_ns, bad))
    if kind == "max":
        bad = keep(v > hi)
        obs = float(inside.max())
        return Verdict(not bad.any(), obs, f"max {obs:.6g} (limit ≤ {hi:g})", *_first_window(t_ns, bad))
    if kind == "range":
        bad = keep((v < lo) | (v > hi))
        vmin, vmax = float(inside.min()), float(inside.max())
        worst = vmin if (lo - vmin) > (vmax - hi) else vmax
        return Verdict(not bad.any(), worst, f"range {vmin:.6g}..{vmax:.6g} (limit {lo:g}..{hi:g})",
                       *_first_window(t_ns, bad))
    if kind == "rate":
        return _rate(t_ns, v, hi, window_s, win)
    if kind == "duration":  # time beyond the bound: above hi, below lo, or outside lo..hi when both are set
        out = np.zeros(len(v), bool)
        if hi is not None:
            out |= v > hi
        if lo is not None:
            out |= v < lo
        what = f"above {hi:g}" if lo is None else f"below {lo:g}" if hi is None else f"outside {lo:g}..{hi:g}"
        longest, a, b = _longest_true_run(t_ns, keep(out))
        passed = longest <= window_s
        return Verdict(passed, longest, f"longest {what}: {longest:.3g} s (limit ≤ {window_s:g} s)",
                       None if passed else a, None if passed else b)
    raise ValueError(f"unknown limit kind {kind!r}")


def validate(kind: str, lo: float | None, hi: float | None, window_s: float | None) -> str | None:
    """Return an error message if the limit spec is incomplete or inconsistent."""
    need = {"min": ("lo",), "max": ("hi",), "range": ("lo", "hi"), "rate": ("hi",), "duration": ("window_s",)}
    if kind not in need:
        return f"kind must be one of {', '.join(KINDS)}"
    vals = {"lo": lo, "hi": hi, "window_s": window_s}
    missing = [k for k in need[kind] if vals[k] is None]
    if missing:
        return f"{kind} limit needs {', '.join(missing)}"
    if kind == "duration" and lo is None and hi is None:
        return "duration limit needs hi (above), lo (below), or both (outside)"
    if kind in ("range", "duration") and lo is not None and hi is not None and lo > hi:
        return f"{kind} needs lo ≤ hi"
    if kind == "rate" and (hi < 0 or window_s is not None and window_s <= 0):
        return "rate limits need a non-negative rate and a positive window"
    if kind == "duration" and window_s < 0:
        return "duration limits must be non-negative"
    return None
