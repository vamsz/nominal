"""Limit checks on one channel's samples. Pure numpy: exact over every sample, no downsampling."""

from typing import NamedTuple

import numpy as np

KINDS = ("min", "max", "range", "rate", "duration")


class Verdict(NamedTuple):
    passed: bool
    observed: float
    detail: str
    t0_ns: int | None  # first violation window (absolute ns), None if passed
    t1_ns: int | None


def _first_window(t: np.ndarray, bad: np.ndarray) -> tuple[int | None, int | None]:
    idx = np.flatnonzero(bad)
    if not len(idx):
        return None, None
    start = idx[0]
    ok_after = np.flatnonzero(~bad[start:])
    end = start + (ok_after[0] - 1 if len(ok_after) else len(bad) - start - 1)
    return int(t[start]), int(t[end])


def _longest_true_run(t: np.ndarray, mask: np.ndarray) -> tuple[float, int | None, int | None]:
    """Longest continuous stretch where mask is True, in seconds (first sample → last sample of the stretch)."""
    if not mask.any():
        return 0.0, None, None
    edges = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1) - 1
    durs = (t[ends] - t[starts]) / 1e9
    k = int(np.argmax(durs))
    return float(durs[k]), int(t[starts[k]]), int(t[ends[k]])


def evaluate(kind: str, lo: float | None, hi: float | None, window_s: float | None,
             t_ns: np.ndarray, v: np.ndarray) -> Verdict:
    if kind == "min":
        bad = v < lo
        obs = float(v.min())
        return Verdict(not bad.any(), obs, f"min {obs:.6g} (limit ≥ {lo:g})", *_first_window(t_ns, bad))
    if kind == "max":
        bad = v > hi
        obs = float(v.max())
        return Verdict(not bad.any(), obs, f"max {obs:.6g} (limit ≤ {hi:g})", *_first_window(t_ns, bad))
    if kind == "range":
        bad = (v < lo) | (v > hi)
        vmin, vmax = float(v.min()), float(v.max())
        worst = vmin if (lo - vmin) > (vmax - hi) else vmax
        return Verdict(not bad.any(), worst, f"range {vmin:.6g}..{vmax:.6g} (limit {lo:g}..{hi:g})",
                       *_first_window(t_ns, bad))
    if kind == "rate":
        dt = np.diff(t_ns) / 1e9
        ok = dt > 0
        rate = np.zeros(len(dt))
        rate[ok] = np.abs(np.diff(v)[ok] / dt[ok])
        obs = float(rate.max()) if len(rate) else 0.0
        bad = np.concatenate([[False], rate > hi])
        return Verdict(not bad.any(), obs, f"max |dv/dt| {obs:.6g}/s (limit ≤ {hi:g}/s)", *_first_window(t_ns, bad))
    if kind == "duration":
        longest, a, b = _longest_true_run(t_ns, v > hi)
        passed = longest <= window_s
        return Verdict(passed, longest, f"longest above {hi:g}: {longest:.3g} s (limit ≤ {window_s:g} s)",
                       None if passed else a, None if passed else b)
    raise ValueError(f"unknown limit kind {kind!r}")


def validate(kind: str, lo: float | None, hi: float | None, window_s: float | None) -> str | None:
    """Return an error message if the limit spec is incomplete or inconsistent."""
    need = {"min": ("lo",), "max": ("hi",), "range": ("lo", "hi"), "rate": ("hi",), "duration": ("hi", "window_s")}
    if kind not in need:
        return f"kind must be one of {', '.join(KINDS)}"
    vals = {"lo": lo, "hi": hi, "window_s": window_s}
    missing = [k for k in need[kind] if vals[k] is None]
    if missing:
        return f"{kind} limit needs {', '.join(missing)}"
    if kind == "range" and lo > hi:
        return "range needs lo ≤ hi"
    if kind in ("rate",) and hi < 0 or kind == "duration" and window_s < 0:
        return "rate/duration limits must be non-negative"
    return None
