"""Learned normal: what this asset's healthy runs look like, learned from the runs themselves - no channel names,
no fault lists, no cause rules. Works on any source (drone, rocket, truck, ship, satellite) that REDline ingests.

1. Every run becomes per-second features: each channel's mean, spread and rate of change, plus, for fast channels
   (>= 100 Hz), its energy in 8 equal frequency bands up to Nyquist.
2. Context is dropped from the data, not from a list: features whose level differs between earlier runs far more
   than inside a run (place, day, heading), or that only drift slowly (temperatures, position, battery).
3. The rest is modelled jointly (robust z-scores -> PCA): a healthy second is explained by how all channels
   normally move together. What the model cannot explain is the residual.
4. Each feature's yardstick is learned by leaving one earlier run out at a time: how badly a *held-out healthy*
   run is predicted. A feature is abnormal in a new run when it is off for a larger share of seconds than it ever
   was in a held-out healthy run.
5. Abnormal features that are off in the same seconds are one finding (a relationship break): several channels
   leaving their normal together is evidence; a single channel is noted at low severity.

Measured on UAV-FD (real hexarotor, Zenodo 7648996): 6 healthy flights -> 0 findings (each held out in turn);
10 % chipped blade on any of the 6 motors -> 6 of 6 found (vibration + control effort + gyro spectrum together);
5 % chip -> not found yet (single scattered channels only).
"""

import numpy as np

W = 1_000_000_000  # 1 s windows
BANDS = 8
MIN_HISTORY = 3  # leave-one-out needs >= 2 runs per fit
CONFIDENT = 5  # runs of history before a learned finding can be critical
MAX_SECONDS = 4 * 3600  # ponytail: longer runs are scored on their first 4 h; chunk if multi-hour tests matter


def features(series: dict[str, tuple], t0: int) -> tuple[list[str], np.ndarray]:
    """series: name -> (t_ns sorted, v). Returns (feature names, seconds x features float32)."""
    cols, arrs = [], []
    nb = 0
    for name, (t, v, *_) in series.items():
        ok = np.isfinite(v) & (t >= t0)
        t, v = t[ok], v[ok].astype(np.float64)
        if len(v) < 50:
            continue
        k = ((t - t0) // W).astype(np.int64)
        keep = k < MAX_SECONDS
        t, v, k = t[keep], v[keep], k[keep]
        if not len(v):
            continue
        n = int(k.max()) + 1
        nb = max(nb, n)
        cnt = np.bincount(k, minlength=n).astype(float)
        ref = v[0]  # subtract before squaring: keeps precision for large offsets (longitude, epoch counters)
        s1, s2 = np.bincount(k, v - ref, n), np.bincount(k, (v - ref) ** 2, n)
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = s1 / cnt
            std = np.sqrt(np.maximum(s2 / cnt - mean ** 2, 0))
        mean[cnt == 0] = np.nan
        std[cnt < 2] = np.nan
        cols += [f"{name}|m", f"{name}|s", f"{name}|d"]
        arrs += [mean + ref, std, np.diff(mean, prepend=np.nan)]
        dt = float(np.median(np.diff(t))) if len(t) > 2 else 0.0
        if 0 < dt <= 10_000_000 and len(v) > 400:  # >= 100 Hz: spectrum per ~1 s segment
            # the measured rate jitters between runs (382 vs 376 Hz); segment length and band labels use the rate
            # rounded to 2 significant figures so the same sensor gets the same features in every run
            # ponytail: a rate right at a rounding boundary can still split; key by sensor + nominal rate if it does
            rate = float(f"{1e9 / dt:.2g}")
            N = int(rate)
            m = len(v) // N
            seg = v[:m * N].reshape(m, N)
            seg = seg - seg.mean(1, keepdims=True)
            P = np.abs(np.fft.rfft(seg * np.hanning(N), axis=1)) ** 2
            edges = np.linspace(1, P.shape[1], BANDS + 1).astype(int)
            hz = np.arange(P.shape[1]) * rate / N
            kk = k[:m * N:N]
            for j in range(BANDS):
                a = np.full(n, np.nan)
                a[kk] = np.log10(P[:, edges[j]:edges[j + 1]].sum(1) + 1e-12)
                cols.append(f"{name}~{hz[edges[j]]:.0f}-{hz[min(edges[j + 1], len(hz) - 1)]:.0f}Hz")
                arrs.append(a)
    X = np.full((nb, len(cols)), np.nan, np.float32)
    for j, a in enumerate(arrs):
        X[:len(a), j] = a
    return cols, X


def channel_of(col: str) -> str:
    return col.split("~")[0] if "~" in col else col.rsplit("|", 1)[0]


def _align(cols: list[str], run: tuple[list[str], np.ndarray]) -> np.ndarray:
    idx = {c: j for j, c in enumerate(run[0])}
    X = np.full((len(run[1]), len(cols)), np.nan, np.float32)
    for j, c in enumerate(cols):
        if c in idx:
            X[:, j] = run[1][:, idx[c]]
    return X


def _smooth(x: np.ndarray, L: int = 31) -> float:
    """Share of the variance a 30 s moving average explains (1 = drifts slowly or constant)."""
    x = x[np.isfinite(x)]
    if len(x) < 2 * L:
        return 1.0
    inner = x[L:-L]
    var = float(np.var(inner))
    if var < 1e-18:
        return 1.0
    ma = np.convolve(x, np.ones(L) / L, "same")[L:-L]
    return 1 - float(np.var(inner - ma)) / var


def fit(runs: list[tuple[list[str], np.ndarray]]) -> dict:
    cols = sorted(set.intersection(*[set(r[0]) for r in runs]))
    Xs = [_align(cols, r) for r in runs]
    with np.errstate(all="ignore"):
        X = np.vstack(Xs)
        med = np.nanmedian(X, 0)
        iqr = np.nanpercentile(X, 75, 0) - np.nanpercentile(X, 25, 0)
        within = np.nanmedian([np.nanpercentile(x, 75, 0) - np.nanpercentile(x, 25, 0) for x in Xs], 0)
        between = np.nanstd([np.nanmedian(x, 0) for x in Xs], 0)
    slow = np.array([c.endswith("|m") and np.median([_smooth(x[:, j]) for x in Xs]) > 0.8 for j, c in enumerate(cols)],
                    dtype=bool)
    keep = np.nan_to_num(iqr) > 1e-9
    # only invariants are evidence: a feature whose level moves between healthy runs by more than 0.3x its spread
    # inside a run describes the conditions (place, day, payload), not health. 0.3 measured on UAV-FD: 2 (loose)
    # flagged 4/6 held-out healthy flights, 0.3 flags 2/6 and still finds 5/6 chipped blades.
    keep &= ~(np.nan_to_num(between) > 0.3 * np.maximum(np.nan_to_num(within), 1e-12)) & ~slow
    cols = [c for c, k in zip(cols, keep, strict=True) if k]
    med, sc = med[keep], iqr[keep] / 1.349
    Z = np.clip(np.nan_to_num((X[:, keep] - med) / sc), -10, 10)
    _, S, Vt = np.linalg.svd(Z, full_matrices=False)
    r = int(np.searchsorted(np.cumsum(S ** 2) / max((S ** 2).sum(), 1e-12), 0.9)) + 1
    return {"cols": cols, "med": med, "sc": sc, "P": Vt[:r].T}


def resid(model: dict, run: tuple[list[str], np.ndarray]) -> np.ndarray:
    X = _align(model["cols"], run)
    with np.errstate(all="ignore"):
        Z = np.clip(np.nan_to_num((X - model["med"]) / model["sc"]), -10, 10)
    return Z - Z @ model["P"] @ model["P"].T


def assess(history: list[tuple[list[str], np.ndarray]], run: tuple[list[str], np.ndarray]) -> dict:
    """history: earlier healthy-enough runs of the same asset (features). Returns findings + what was learned."""
    if len(history) < MIN_HISTORY:
        return {"findings": [], "learned": {"history": len(history), "needs": MIN_HISTORY}}
    loo = [fit([h for j, h in enumerate(history) if j != i]) for i in range(len(history))]
    R = [resid(m, history[i]) for i, m in enumerate(loo)]
    pool: dict[str, list] = {}
    for m, r in zip(loo, R, strict=True):
        for j, c in enumerate(m["cols"]):
            pool.setdefault(c, []).append(np.abs(r[:, j]))
    scale = {c: float(np.percentile(np.concatenate(v), 99)) + 1e-6 for c, v in pool.items()}
    tol: dict[str, float] = {}
    for m, r in zip(loo, R, strict=True):
        frac = (np.abs(r) / np.array([scale[c] for c in m["cols"]]) > 1.5).mean(0)
        for c, f in zip(m["cols"], frac, strict=True):
            tol[c] = max(tol.get(c, 0.0), float(f))
    model = fit(history)
    r = resid(model, run)
    S = np.array([scale.get(c, np.inf) for c in model["cols"]])
    z = np.abs(r) / S
    M = z > 1.5
    frac = M.mean(0)
    hit = [j for j, c in enumerate(model["cols"]) if c in tol and frac[j] > tol[c] + 0.1]
    # a level that only drifts slowly in this run (a bias, position, temperature) is this run's condition, not a
    # change in behaviour: its rate of change (|d) is still judged
    X = _align(model["cols"], run)
    hit = [j for j in hit if not (model["cols"][j].endswith("|m") and _smooth(X[:, j].astype(np.float64)) > 0.8)]
    findings = []
    left = sorted(hit, key=lambda j: -frac[j])
    while left:  # features off in the same seconds (Jaccard >= 0.3) are one relationship break
        seed = left[0]
        grp = [j for j in left if (M[:, seed] & M[:, j]).sum() >= 0.3 * (M[:, seed] | M[:, j]).sum()]
        left = [j for j in left if j not in grp]
        chans = list(dict.fromkeys(channel_of(model["cols"][j]) for j in grp))
        both = M[:, grp].sum(1) >= min(2, len(grp))
        t = float(np.argmax(both)) if both.any() else None
        parts = []
        for j in grp[:6]:
            c = model["cols"][j]
            sign = np.sign(np.nanmedian(r[M[:, j], j])) if M[:, j].any() else 0
            what = {"|m": "level", "|s": "fluctuation", "|d": "rate of change"}.get(c[-2:],
                                                                                   "energy " + c.split("~")[-1])
            parts.append(f"{channel_of(c)} {what} {'higher' if sign > 0 else 'lower'} "
                         f"(off {frac[j]:.0%} of the run, healthy max {tol[c]:.0%})")
        n = len(chans)
        findings.append({
            # critical only once the normal rests on >= 5 runs: with 3-4, a new site or payload still looks new
            "kind": "learned", "severity": "info" if n < 2 else "critical" if n >= 3 and len(history) >= CONFIDENT
            else "warning",
            "channel": chans[0], "channels": chans[:50], "t": t, "score": float(frac[grp].sum()),
            "text": (f"{n} channel{'s' * (n > 1)} left this asset's learned normal together"
                     f"{f' from t={t:.0f} s' if t is not None else ''}, never seen in {len(history)} earlier runs: "
                     if n > 1 else f"{chans[0]} outside this asset's learned normal "
                     f"(not seen in {len(history)} earlier runs): ") + "; ".join(parts)})
    return {"findings": findings, "learned": {"history": len(history), "features": len(model["cols"]),
                                              "components": int(model["P"].shape[1])}}


def to_bytes(run: tuple[list[str], np.ndarray]) -> bytes:
    import io

    b = io.BytesIO()
    np.savez_compressed(b, cols=np.array(run[0]), X=run[1])
    return b.getvalue()


def from_bytes(data: bytes) -> tuple[list[str], np.ndarray]:
    import io

    z = np.load(io.BytesIO(data), allow_pickle=False)
    return [str(c) for c in z["cols"]], z["X"]
