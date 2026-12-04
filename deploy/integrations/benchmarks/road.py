"""ROAD (real CAN, ORNL, CC BY 4.0): learn normal from ambient dyno drives, score every attack capture."""
import json
import os
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "api"))
from app import learned, parsers

R = pathlib.Path(os.environ.get("ROAD_DIR", "K:/redline-tools/data/road/road"))  # Zenodo 10462796
DBC = str(R / "signal_extractions/DBC/anonymized.dbc")
C = R.parent / "feat"
C.mkdir(exist_ok=True)


def load(path):
    f = C / (path.stem + ".npz")
    if f.exists():
        return learned.from_bytes(f.read_bytes())
    s = {}
    for c in parsers.parse(str(path), "candump", DBC):
        ok = np.isfinite(c.v)
        o = np.argsort(c.t_ns[ok], kind="stable")
        s[c.name] = (c.t_ns[ok][o], c.v[ok][o])
    t0 = min(int(t[0]) for t, _ in s.values() if len(t))
    run = learned.features(s, t0)
    f.write_bytes(learned.to_bytes(run))
    return run


amb = sorted(p for p in (R / "ambient").glob("*.log") if "dyno" in p.name and "all_bits" not in p.name)
hist = {p.stem: load(p) for p in amb}
print("history", {k: v[1].shape for k, v in hist.items()})
for n, run in hist.items():  # held-out healthy
    res = learned.assess([v for k, v in hist.items() if k != n], run)
    fs = [f for f in res["findings"] if f["severity"] != "info"]
    print(f"AMBIENT {n:42s} findings {len(fs)}", [f["text"][:110] for f in fs[:2]])
meta = json.loads((R / "attacks/capture_metadata.json").read_text())
H = list(hist.values())
for p in sorted((R / "attacks").glob("*.log")):
    m = meta[p.stem]
    a, b = m.get("injection_interval") or [None, None]
    res = learned.assess(H, load(p))
    fs = [f for f in res["findings"] if f["severity"] != "info" and f["t"] is not None]
    inside = [f for f in fs if a is not None and a - 2 <= f["t"] <= b + 2]
    first = min((f["t"] for f in inside), default=None)
    aid = m.get("injection_id") or m.get("injected_aid") or m.get("injection_aid")
    hitaid = aid and any(str(aid).lower().lstrip("0x").lstrip("0") in c.lower() for f in inside for c in f["channels"])
    print(f"ATTACK {p.stem:40s} inj {a}-{b} aid {aid}  found {'YES' if inside else 'no '} "
          f"delay {None if first is None else round(first - a, 1)}  names-aid {bool(hitaid)}  other {len(fs) - len(inside)}")
