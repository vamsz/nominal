import os
import pathlib
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "api"))
from app import learned, parsers

D = pathlib.Path(os.environ.get("UAVFD_DIR", "K:/redline-tools/data/uavfd"))  # Zenodo 7648996
C = D / "feat3"
C.mkdir(exist_ok=True)


def load(name):
    f = C / f"{name}.npz"
    if f.exists():
        return learned.from_bytes(f.read_bytes())
    acc = {}
    for c in parsers.parse(str(D / f"{name}.mat"), "mat"):
        acc.setdefault(c.name, []).append((c.t_ns, c.v))
    s = {}
    for n, parts in acc.items():
        t = np.concatenate([p[0] for p in parts]); v = np.concatenate([p[1] for p in parts])
        o = np.argsort(t, kind="stable"); s[n] = (t[o], v[o])
    t0 = min(int(t[0]) for t, _ in s.values() if len(t))
    run = learned.features(s, t0)
    f.write_bytes(learned.to_bytes(run))
    return run


H = [f"NO_FAULT{k}" for k in range(1, 7)]
F = [f"FAULT_M{k}_{p}" for p in (10, 5) for k in range(1, 7)]
runs = {n: load(n) for n in H + F}
print("feature file sizes MB", {n: round((C / f"{n}.npz").stat().st_size / 1e6, 1) for n in H[:2]})
for n in H + F:
    hist = [runs[h] for h in H if h != n]
    t = time.perf_counter()
    res = learned.assess(hist, runs[n])
    fs = [f for f in res["findings"] if f["severity"] != "info"]
    print(f"{n:12s} {time.perf_counter() - t:5.1f}s  findings {len(fs)}", [f["text"][:150] for f in fs[:2]])
