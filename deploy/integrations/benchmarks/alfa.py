"""ALFA (CMU AirLab, KiltHub 12707963, CC BY 4.0): real Carbon-Z fixed-wing UAV, 47 autonomous flights; 23 sudden
full engine failures, 24 control-surface failures (aileron / rudder / elevator), 10 healthy flights. Every ROS topic
the dataset ships (IMU, GPS, airspeed, RC in/out, controller errors, battery, wind) is a channel; the failure_status
topics are the labels and are never shown to the engine.

Replayed as the product sees it, oldest first: each flight is judged against the 10 latest earlier flights the engine
did not flag. Scores: failure caught (a non-info finding at or after the injected failure, within 30 s), delay,
false alarm (a non-info finding before the failure / on a healthy flight). Usage: ALFA_DIR=.../processed python alfa.py
"""
import csv
import os
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "api"))
from app import learned

D = pathlib.Path(os.environ.get("ALFA_DIR", "K:/redline-tools/data/alfa/processed/processed"))
FC = D.parent / "feat"
FC.mkdir(exist_ok=True)
SKIP = ("seq", "stamp", "frame_id", "status", "covariance")


def load(seq: pathlib.Path):
    series, onset = {}, None
    for p in sorted(seq.glob("*.csv")):
        topic = p.stem[len(seq.name) + 1:]
        rows = list(csv.reader(p.read_text().splitlines()))
        if len(rows) < 3:
            continue
        if topic.startswith("failure_status"):
            on = [int(r[0]) for r in rows[1:] if r[1] not in ("0", "0.0")]
            onset = min([onset, *on]) if onset and on else (on[0] if on else onset)
            continue
        t = np.array([int(r[0]) for r in rows[1:]])
        for j, name in enumerate(rows[0][1:], 1):
            if any(s in name for s in SKIP):
                continue
            try:
                v = np.array([float(r[j]) if j < len(r) and r[j] != "" else np.nan for r in rows[1:]])
            except ValueError:
                continue
            ok = np.isfinite(v)
            if ok.sum() > 2 and np.ptp(v[ok]) > 0:
                series[f"{topic}.{name.removeprefix('field.')}"] = (t[ok], v[ok])
    return series, onset


seqs = sorted(p for p in D.iterdir() if p.is_dir() and "no_ground_truth" not in p.name)
runs = []
for p in seqs:
    f = FC / f"{p.name}.npz"
    s, onset = load(p)
    t0 = min(int(t[0]) for t, _ in s.values())
    if f.exists():
        feats = learned.from_bytes(f.read_bytes())
    else:
        feats = learned.features(s, t0)
        f.write_bytes(learned.to_bytes(feats))
    runs.append((p.name, feats, None if onset is None else (onset - t0) / 1e9))

hist, sigs, res = [], [], []
for name, feats, onset in runs:
    if len(hist) >= learned.MIN_HISTORY:
        out = learned.assess(hist[-10:], feats)
        learned.mark_recurring(out["findings"], sigs[-10:][::-1])
        sigs.append(learned.signature(out["findings"]))
        real = [f for f in out["findings"] if f["severity"] != "info" and f["t"] is not None
                and f["kind"] in ("learned", "transient")]
        hit = next((f for f in sorted(real, key=lambda f: f["t"])
                    if onset is not None and onset - 1 <= f["t"] <= onset + 30), None)
        res.append({"run": name.split("_", 2)[-1], "fault": onset is not None, "caught": hit is not None,
                    "false": sum(1 for f in real if onset is None or f["t"] < onset - 1),
                    "delay": None if hit is None else round(hit["t"] - onset, 1),
                    "top": (hit or (real or [{"text": ""}])[0])["text"][:400]})
        if real:
            continue
    hist.append(feats)

faults = [r for r in res if r["fault"]]
caught = sum(r["caught"] for r in faults)
print(f"ALFA: {len(faults)} failure flights judged, caught {caught} ({caught / max(len(faults), 1):.0%}), "
      f"median delay {np.median([r['delay'] for r in faults if r['caught']] or [np.nan]):.1f} s, "
      f"flights with false alarms {sum(r['false'] > 0 for r in res)}/{len(res)} "
      f"(healthy flights {sum(r['false'] > 0 for r in res if not r['fault'])}/{sum(not r['fault'] for r in res)})")
for r in res:
    print(f"  {r['run'][:40]:40s} {'CAUGHT' if r['caught'] else 'missed' if r['fault'] else 'health'} "
          f"delay {r['delay']} false {r['false']} | {r['top']}")
