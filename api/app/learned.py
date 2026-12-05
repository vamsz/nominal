"""Learned normal: what this asset's healthy runs look like, learned from the runs themselves - no channel names,
no fault lists, no cause rules. Works on any source (drone, rocket, truck, ship, satellite) that REDline ingests.

1. Every run becomes per-second features: each channel's mean, spread and rate of change, its message rate, plus,
   for fast channels (>= 100 Hz), its energy in 8 equal frequency bands up to Nyquist.
2. Each feature is predicted from its most correlated features on other channels (ridge): what the product's parts
   do together. What the model cannot explain is the residual.
3. No thresholds. Every decision is read off held-out healthy runs (each earlier run predicted by a model that never
   saw it), so it calibrates itself to whatever this asset is:
   - time is cut into blocks as long as the residuals' integrated autocorrelation time (Geyer 1992);
   - per feature and block: conformal p of its mean |residual| (Bates, Candes, Lei, Romano, Sesia, Ann. Stat. 2023);
   - per feature over time: a conformal test martingale with the mixture betting function (Vovk; Volkhonskiy et al.
     COPA 2017), as a CUSUM: evidence that this feature changed, and where (the change point). Deflated by the design
     effect 1 + (L-1) ICC (Kish 1965), the ICC estimated from held-out runs: a level set by the site or mission is
     one fact per run however long the run, a vibration that varies inside every run keeps its full weight;
   - per feature: that evidence against what each held-out healthy run piled up on the same feature (nested),
     Student-t prediction interval with an empirical-Bayes moderated spread (Smyth 2004, limma), and it must also
     beat the distribution-free Ville bound -> p. A site or logging rate that differs run to run piles up evidence
     in healthy runs too, so it stays quiet; a vibration that never moved in any healthy run does not;
   - across features: Benjamini-Hochberg at ALPHA. Features whose abnormal stretches overlap in time are one finding,
     explained in the order their evidence began (CUSUM change points).

ALPHA is the only setting and it is a risk the customer chooses, not something fitted to a dataset.
"""

import os

import numpy as np

W = 1_000_000_000  # 1 s windows
BANDS = 8
MIN_HISTORY = 3  # leave-one-out needs >= 2 runs per fit
ALPHA = 0.01  # accepted chance that a healthy run raises a learned finding: a product risk choice, never fitted
MAX_SECONDS = 4 * 3600  # ponytail: longer runs are scored on their first 4 h; chunk if multi-hour tests matter


def features(series: dict[str, tuple], t0: int) -> tuple[list[str], np.ndarray]:
    """series: name -> (t_ns sorted, v). Returns (feature names, seconds x features float32)."""
    cols, arrs = [], []
    nb = 0
    seen_msgs: set[str] = set()
    msg_of = _messages(series)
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
        msg = msg_of[name]  # message rate, once per message (all its fields share it): injected or
        if msg not in seen_msgs:  # lost messages change it before any value does
            seen_msgs.add(msg)
            cols.append(f"{msg}|n")
            arrs.append(cnt)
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


def _messages(series: dict[str, tuple]) -> dict[str, str]:
    """Channel -> its message: channels sampled at exactly the same instants were sent together, whatever the format
    calls them. Labelled by the names' common prefix (IMU.AccX + IMU.AccY -> IMU), else the first name."""
    groups: dict[tuple, list[str]] = {}
    for name, (t, *_) in series.items():
        if len(t):
            groups.setdefault((len(t), int(t[0]), int(t[-1]), int(t[len(t) // 2])), []).append(name)
    out: dict[str, str] = {}
    used: set[str] = set()
    for names in groups.values():
        p = os.path.commonprefix(names) if len(names) > 1 else ""
        while p and any(len(n) > len(p) and n[len(p)].isalnum() for n in names):  # never cut mid-word: XKF1.P
            p = p[:-1]
        label = p.rstrip("._-:/[ ")
        label = min(names) if not label or label in used else label
        used.add(label)
        out.update(dict.fromkeys(names, label))
    return out


def channel_of(col: str) -> str:
    return col.split("~")[0] if "~" in col else col.rsplit("|", 1)[0]


def _align(cols: list[str], run: tuple[list[str], np.ndarray]) -> np.ndarray:
    idx = {c: j for j, c in enumerate(run[0])}
    X = np.full((len(run[1]), len(cols)), np.nan, np.float32)
    for j, c in enumerate(cols):
        if c in idx:
            X[:, j] = run[1][:, idx[c]]
    return X


def fit(runs: list[tuple[list[str], np.ndarray]]) -> dict:
    seen: dict[str, int] = {}
    for r in runs:
        for c in set(r[0]):
            seen[c] = seen.get(c, 0) + 1
    # a feature missing from one run (a constant topic that run) still counts: present in >= 80 % of them
    cols = sorted(c for c, k in seen.items() if k >= max(2, int(np.ceil(COVER * len(runs)))))
    Xs = [_align(cols, r) for r in runs]
    with np.errstate(all="ignore"):
        X = np.vstack(Xs)
        med = np.nanmedian(X, 0)
        iqr = np.nanpercentile(X, 75, 0) - np.nanpercentile(X, 25, 0)
    # nothing is cut for being "context": a level that differs from run to run (site, day, temperature) simply gets
    # wide held-out residuals, so its p-values stay large - calibration, not a rule, keeps it quiet
    keep = np.nan_to_num(iqr) > 1e-9  # constant in history: nothing to learn
    cols = [c for c, k in zip(cols, keep, strict=True) if k]
    med, sc = med[keep], iqr[keep] / 1.349
    Z = np.clip(np.nan_to_num((X[:, keep] - med) / sc), -10, 10).astype(np.float32)
    idx, B = _relations(Z, cols)
    return {"cols": cols, "med": med, "sc": sc, "idx": idx, "B": B}


PARTNERS = 5
COVER = 0.8  # a feature counts when >= 80 % of the runs have it (a topic constant in one run drops out of that run)


def _relations(Z: np.ndarray, cols: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """Each feature's PARTNERS most correlated features on OTHER channels, and ridge weights predicting it from them:
    what this product's parts do together (command -> actuator, pressure -> thrust, speed -> wheel rpm), learned."""
    F = Z.shape[1]
    sd = Z.std(0)
    Zn = (Z - Z.mean(0)) / np.where(sd > 0, sd, 1)
    C = np.abs(Zn.T @ Zn) / max(len(Z), 1)
    ch = np.array([channel_of(c) for c in cols])
    C[ch[:, None] == ch[None, :]] = -1  # never predict a channel from itself
    P = min(PARTNERS, max(F - 1, 1))
    idx = np.argsort(-C, 1)[:, :P]
    B = np.zeros((F, P), np.float32)
    lam = 0.05 * len(Z)
    for j in range(F):
        A = Z[:, idx[j]]
        B[j] = np.linalg.solve(A.T @ A + lam * np.eye(P), A.T @ Z[:, j])
    return idx, B


def resid(model: dict, run: tuple[list[str], np.ndarray]) -> np.ndarray:
    X = _align(model["cols"], run)
    with np.errstate(all="ignore"):
        Z = np.clip(np.nan_to_num((X - model["med"]) / model["sc"]), -10, 10).astype(np.float32)
    out = np.empty_like(Z)
    for i in range(0, len(Z), 2000):  # bounded memory: rows x features x partners
        z = Z[i:i + 2000]
        out[i:i + 2000] = z - np.einsum("tfp,fp->tf", z[:, model["idx"]], model["B"])
    out[:, np.isnan(X).all(0)] = 0  # a feature this run does not have is not judged
    return out


def prepare(history: list[tuple[list[str], np.ndarray]]) -> dict:
    """Learn the normal once, reused for every new run and, live, for every new second: the model, the block length,
    each feature's held-out healthy residuals (block p-values are read from them) and how much evidence each feature
    piled up in a held-out healthy run (what a new run's evidence is compared with)."""
    model = fit(history)
    loo = [fit([h for j, h in enumerate(history) if j != i]) for i in range(len(history))]
    R = [np.abs(resid(m, history[i])) for i, m in enumerate(loo)]
    has = [~np.isnan(_align(m["cols"], history[i])).all(0) for i, m in enumerate(loo)]
    taus = [float(np.median(_iat(r[:, h]))) for r, h in zip(R, has, strict=True) if h.any() and len(r) >= 8]
    B = max(1, int(np.ceil(np.median(taus)))) if taus else 1
    runs: dict[str, dict[int, np.ndarray]] = {}  # feature -> held-out run -> its block statistics
    pool: dict[str, list] = {}
    for i, (m, r, h) in enumerate(zip(loo, R, has, strict=True)):
        blk = _blocks(r, B)
        for j, c in enumerate(m["cols"]):
            if h[j]:
                runs.setdefault(c, {})[i] = blk[:, j]
                pool.setdefault(c, []).append(r[:, j])
    feats = [c for c in model["cols"] if len(runs.get(c, {})) >= 2]  # judged once >= 2 held-out runs have it
    # nested: each held-out run's evidence read against the OTHER runs only - exactly how a new run is read
    cus = {c: {i: _cusum(_bet(_p(np.sort(np.concatenate([v for k, v in runs[c].items() if k != i])), x)))
               for i, x in runs[c].items()} for c in feats}
    icc = {c: _icc(list(runs[c].values())) for c in feats}
    # how much (dependence-corrected) evidence each held-out healthy run piled up per feature
    return {"model": model, "B": B, "feats": feats, "history": len(history), "icc": icc,
            "cal": {c: np.sort(np.concatenate(list(runs[c].values()))) for c in feats},
            "ev": _moderate({c: np.array([_eff(S, icc[c])[0] for S in v.values()]) for c, v in cus.items()}),
            # a typical held-out residual per feature: the yardstick wear trends are measured in (insights.trend_of)
            "scale": {c: float(np.percentile(np.concatenate(pool[c]), 99)) + 1e-6 for c in feats}}


def _iat(A: np.ndarray) -> np.ndarray:
    """Integrated autocorrelation time of each column (Geyer 1992, initial positive sequence): how many seconds of
    this residual are worth one independent observation."""
    n = len(A)
    A = A - A.mean(0)
    F = np.fft.rfft(A, 2 * n, axis=0)
    acf = np.fft.irfft(F * np.conj(F), axis=0)[:n]
    v = acf[0]
    tau = np.ones(A.shape[1])
    ok = v > 0
    m = n // 2
    G = (acf[:2 * m, ok] / v[ok]).reshape(m, 2, -1).sum(1)  # Gamma_k = rho_2k + rho_2k+1
    keep = np.cumprod(G > 0, axis=0)
    tau[ok] = np.maximum(1.0, -1 + 2 * (G * keep).sum(0))
    return tau


def _icc(groups: list[np.ndarray]) -> float:
    """Intraclass correlation of a feature's block statistics across held-out runs (one-way ANOVA, method of
    moments): the share of its variation that is between runs. A level set by the site, the day or the mission is
    ~1 - its blocks repeat one fact about the run; a vibration that varies inside every run is ~0."""
    g = [x[np.isfinite(x)] for x in groups]
    g = [x for x in g if len(x)]
    n = np.array([len(x) for x in g], float)
    N, k = n.sum(), len(g)
    if k < 2 or N <= k:
        return 0.0
    grand = np.concatenate(g).mean()
    msb = sum(len(x) * (x.mean() - grand) ** 2 for x in g) / (k - 1)
    msw = sum(((x - x.mean()) ** 2).sum() for x in g) / (N - k)
    n0 = (N - (n ** 2).sum() / N) / (k - 1)
    sb = max(0.0, (msb - msw) / n0)
    return float(sb / (sb + msw)) if sb + msw > 0 else 0.0


def _eff(S: np.ndarray, icc: float) -> tuple[float, int, int]:
    """(evidence, change point, peak) of a CUSUM, the evidence deflated by the design effect 1 + (L-1) ICC of its L
    blocks (Kish 1965): blocks that repeat one fact about the run count as one observation, not L."""
    if not len(S):
        return 0.0, 0, 0
    peak = int(np.argmax(S))
    zero = np.flatnonzero(S[:peak] == 0)  # the CUSUM change point: where this stretch of evidence began
    cp = int(zero[-1]) + 1 if len(zero) else 0
    return float(S[peak]) / (1 + (peak - cp) * icc), cp, peak


def _blocks(A: np.ndarray, B: int) -> np.ndarray:
    """Mean of each complete B-second block (a partial last block waits for its remaining seconds)."""
    k = len(A) // B
    return A[:k * B].reshape(k, B, -1).mean(1) if k else np.empty((0, A.shape[1]))


def _p(ref: np.ndarray, s: np.ndarray) -> np.ndarray:
    """Conformal p-value of each s against the sorted healthy reference: share of healthy values >= s (with +1)."""
    s = np.asarray(s, float)
    p = (1 + len(ref) - np.searchsorted(ref, s, "left")) / (len(ref) + 1)
    return np.where(np.isnan(s), np.nan, p)


def _bet(p: np.ndarray) -> np.ndarray:
    """log of the mixture betting function g(p) = int_0^1 e p^(e-1) de = (p(a-1)+1)/(p a^2), a = ln p: it needs no
    parameter and is a valid bet against 'p is uniform' (integrates to 1). An unjudged block bets nothing."""
    with np.errstate(all="ignore"):
        a = np.log(p)
        g = np.where(p > 1 - 1e-9, 0.5, (p * (a - 1) + 1) / (p * a * a))
        return np.where(np.isfinite(p), np.log(g), 0.0)


def _cusum(lg: np.ndarray) -> np.ndarray:
    """CUSUM of the conformal martingale: log evidence that something changed, at every block."""
    out, s = np.empty(len(lg)), 0.0
    for b, x in enumerate(lg):
        s = max(0.0, s + x)
        out[b] = s
    return out


def _moderate(ev: dict[str, np.ndarray]) -> dict[str, tuple[float, float, float, int]]:
    """Per feature: (mean, moderated sd, degrees of freedom, runs) of held-out evidence. With 3-10 runs a feature's
    own spread is too uncertain to judge 1000 features by, so it borrows strength from all of them: empirical-Bayes
    moderated variance (Smyth 2004, limma). The prior (d0, s0^2) is estimated from this asset's own features by the
    method of moments on log variances - nothing chosen by hand."""
    from scipy.special import digamma, polygamma

    c = list(ev)
    n = np.array([len(ev[k]) for k in c], float)
    mu = np.array([ev[k].mean() for k in c])
    s2 = np.array([ev[k].var(ddof=1) for k in c])
    d = n - 1
    ok = s2 > 0
    d0, s0 = np.inf, float(np.mean(s2[ok])) if ok.any() else 0.0
    if ok.sum() >= 3:
        e = np.log(s2[ok]) - digamma(d[ok] / 2) + np.log(d[ok] / 2)
        extra = float(np.var(e, ddof=1) - np.mean(polygamma(1, d[ok] / 2)))
        if extra > 0:  # inverse trigamma by Newton (Smyth 2004, appendix)
            y = 0.5 + 1 / extra
            for _ in range(50):
                tri = float(polygamma(1, y))
                step = tri * (1 - tri / extra) / float(polygamma(2, y))
                y += step
                if -step / y < 1e-8:
                    break
            d0 = 2 * y
            s0 = float(np.exp(np.mean(e) + digamma(d0 / 2) - np.log(d0 / 2)))
    post = np.full(len(c), s0) if not np.isfinite(d0) else (d0 * s0 + d * s2) / (d0 + d)
    return {k: (float(mu[i]), float(np.sqrt(post[i])), float(d0 + d[i]), int(n[i])) for i, k in enumerate(c)}


def _evidence_p(prep: dict, feats: list[str], e: np.ndarray, nb: int) -> np.ndarray:
    """How often a healthy run piles up this much evidence e on each feature (over nb blocks). Two tests, and a feature
    counts only if both reject (intersection-union, Berger 1982):
    - against whole held-out healthy runs: one-sided Student-t prediction interval for a new run, moderated spread.
      On the evidence itself, not its log: the maximum of a CUSUM has an exponential tail, so a location-scale
      family fits it directly. A live, partial run is held to the same whole-run reference, so live never flags
      what the finished run would clear;
    - distribution-free: under 'nothing changed' a CUSUM over b blocks reaches e^E with probability <= b e^-E (Ville's
      inequality, union over start blocks) - no fitted distribution can claim more."""
    from scipy.special import ndtr
    from scipy.stats import t as student

    mu, sd, df, n = (np.array(x) for x in zip(*(prep["ev"][c] for c in feats), strict=True))
    with np.errstate(all="ignore"):
        z = (e - mu) / (sd * np.sqrt(1 + 1 / n))
        p = np.where(np.isfinite(df), student.sf(z, np.where(np.isfinite(df), df, 1)), ndtr(-z))
    p = np.where(sd > 0, p, np.where(e > mu, 0.0, 1.0))
    return np.maximum(p, np.minimum(1.0, max(nb, 1) * np.exp(-e)))


def _bh(p: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg at level ALPHA: indices that pass (false discovery rate <= ALPHA across features)."""
    m = int(np.isfinite(p).sum())
    order = np.argsort(np.where(np.isfinite(p), p, np.inf))[:m]
    ok = np.flatnonzero(p[order] <= ALPHA * np.arange(1, m + 1) / max(m, 1))
    return order[:ok[-1] + 1] if len(ok) else order[:0]


def _findings(prep: dict, run: tuple[list[str], np.ndarray]) -> list[dict]:
    model, B, feats = prep["model"], prep["B"], prep["feats"]
    cols = model["cols"]
    if not feats:
        return []
    jf = [cols.index(c) for c in feats]
    r = resid(model, run)[:, jf]
    absent = np.isnan(_align(feats, run)).all(0)
    blk = _blocks(np.abs(r), B)
    if not len(blk):
        return []
    cs = [_cusum(_bet(_p(prep["cal"][c], blk[:, j]))) if not absent[j] else np.zeros(len(blk))
          for j, c in enumerate(feats)]
    ef = [_eff(S, prep["icc"][c]) for S, c in zip(cs, feats, strict=True)]
    pv = _evidence_p(prep, feats, np.array([x[0] for x in ef]), len(blk))
    pv[absent] = np.nan  # a feature this run does not have is not judged
    hits = [(ef[j][1], ef[j][2], int(j), float(pv[j])) for j in _bh(pv)]  # (change point, peak block, feature, p)
    hits.sort()
    groups: list[list] = []  # features whose abnormal stretches overlap in time: one event
    for h in hits:
        if groups and h[0] <= max(x[1] for x in groups[-1]):
            groups[-1].append(h)
        else:
            groups.append([h])
    out = []
    for g in groups:
        g.sort(key=lambda h: h[3])
        chans = list(dict.fromkeys(channel_of(feats[h[2]]) for h in g))
        a, b = min(h[0] for h in g), max(h[1] for h in g)
        parts = []
        for _s, _e, j, pj in g[:6]:
            c = feats[j]
            seg = r[a * B:(b + 1) * B, j]
            what = {"|m": "level", "|s": "fluctuation", "|d": "rate of change", "|n": "message rate"}.get(
                c[-2:], "energy " + c.split("~")[-1])
            follows = ", ".join(dict.fromkeys(channel_of(cols[k]) for k in model["idx"][cols.index(c)][:2]))
            parts.append(f"{channel_of(c)} {what} {'higher' if np.median(seg) > 0 else 'lower'} than its partners "
                         f"predict ({follows}; p={pj:.0e})")
        first: dict[str, int] = {}
        for s0, _e, j, _pv in g:
            first.setdefault(channel_of(feats[j]), s0)
            first[channel_of(feats[j])] = min(first[channel_of(feats[j])], s0)
        order = sorted(first.items(), key=lambda x: x[1])
        if len(order) > 1:  # which channel broke first: the likely origin; the rest follow it
            parts.insert(0, "first to break: " + ", then ".join(f"{ch} (t={t1 * B} s)" for ch, t1 in order[:4]))
        n, t, hn = len(chans), float(a * B), prep["history"]
        out.append({
            "kind": "learned", "severity": "critical" if n >= 2 else "warning",
            "channel": chans[0], "channels": chans[:50], "t": t, "t_end": float((b + 1) * B),
            "score": float(max(cs[h[2]][h[1]] for h in g)), "top": [(channel_of(feats[h[2]]), h[3]) for h in g[:5]],
            "text": (f"{n} channels left this asset's learned normal together from t={t:.0f} s, never seen in {hn} "
                     f"earlier runs: " if n > 1 else
                     f"{chans[0]} outside this asset's learned normal from t={t:.0f} s (not seen in {hn} earlier "
                     f"runs): ") + "; ".join(parts)})
    return out


def live_seconds(prep: dict, run: tuple[list[str], np.ndarray]) -> list[dict]:
    """The same test on a partial, live run. Its evidence only grows, and it is held to the whole-run reference: what
    is flagged live stays flagged at the end."""
    return _findings(prep, run)


def assess(history: list[tuple[list[str], np.ndarray]], run: tuple[list[str], np.ndarray],
           prep: dict | None = None) -> dict:
    """history: earlier healthy-enough runs of the same asset (features). Returns findings + what was learned."""
    if len(history) < MIN_HISTORY:
        return {"findings": [], "learned": {"history": len(history), "needs": MIN_HISTORY}}
    prep = prep or prepare(history)
    return {"findings": _findings(prep, run),
            "learned": {"history": len(history), "features": len(prep["feats"]), "block_s": prep["B"]}}


KINDS = ("learned",)  # findings this module makes
RECUR = 2  # same channels broke together in >= this many recent runs -> a known recurring event, not a new fault


def _size(f: dict) -> float:
    return f.get("peak") or f.get("score") or 0.0


def signature(findings: list[dict]) -> list[tuple[set[str], float]]:
    """(channels, size) of a run's learned/transient findings (including ones already marked recurring)."""
    return [(set(f["channels"]), _size(f)) for f in findings if f.get("kind") in KINDS
            and (f.get("severity") != "info" or f.get("recurring"))]


def mark_recurring(findings: list[dict], past: list[list]) -> list[dict]:
    """A finding whose channels broke the same way (Jaccard >= 0.5, at most 2x as hard) in RECUR+ of the recent runs
    is something this asset does routinely (a daily manoeuvre, a mode switch): downgraded to info and labelled, so
    the run can join the normal. The same channels breaking far harder stays a fault.
    ponytail: a real fault repeating at the same size is downgraded on its 3rd run; trends + 'mark normal' cover it."""
    for f in findings:
        if f.get("kind") not in KINDS or f["severity"] == "info":
            continue
        s, size = set(f["channels"]), _size(f)
        n = sum(any(len(s & p) / len(s | p) >= 0.5 and size <= 2 * ps for p, ps in sig) for sig in past)
        if n >= RECUR:
            f.update(severity="info", recurring=n,
                     text=f"recurring, seen in {n} of the last {len(past)} runs: {f['text']}")
    return findings


def to_bytes(run: tuple[list[str], np.ndarray]) -> bytes:
    import io

    b = io.BytesIO()
    np.savez_compressed(b, cols=np.array(run[0]), X=run[1])
    return b.getvalue()


def from_bytes(data: bytes) -> tuple[list[str], np.ndarray]:
    import io

    z = np.load(io.BytesIO(data), allow_pickle=False)
    return [str(c) for c in z["cols"]], z["X"]
