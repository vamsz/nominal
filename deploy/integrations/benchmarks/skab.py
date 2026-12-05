"""SKAB (Skoltech Anomaly Benchmark, github.com/waico/SKAB, GPL-3.0): a real water-circulation pump testbed, 8 sensors
at 1 Hz (2 accelerometers, motor current, voltage, pressure, 2 temperatures, flow). 34 experiments, each part normal,
part fault: inlet / outlet valve closed, leaks, rotor imbalance, cavitation, hot water.

Replayed as the product sees it, oldest first: the anomaly-free recording split into 20-min runs = commissioning
history; every later run is judged against the 10 latest earlier runs the engine did not flag.
Scores per experiment: fault caught (a non-info finding starting inside the labelled fault), caught-but-recurring
(found, downgraded because the same break was seen in recent runs), false alarm (a non-info finding starting in its
normal part). Usage: SKAB_DIR=.../SKAB/data python skab.py"""
import csv
import os
import pathlib
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "api"))
from app import learned

D = pathlib.Path(os.environ.get("SKAB_DIR", "K:/redline-tools/data/skab/repo/data"))
S = 10**9


def load(p):
    rows = list(csv.DictReader(p.read_text().splitlines(), delimiter=";"))
    t = np.array([int(datetime.fromisoformat(r["datetime"]).timestamp()) * S for r in rows])
    sig = [k for k in rows[0] if k not in ("datetime", "anomaly", "changepoint")]
    series = {k: (t, np.array([float(r[k]) for r in rows])) for k in sig}
    lab = np.array([float(r.get("anomaly") or 0) for r in rows])
    return t, series, lab


runs = []  # (start, name, series, t, labels)
t, s, lab = load(D / "anomaly-free" / "anomaly-free.csv")
for a in range(0, len(t) - 600, 1200):
    runs.append((t[a], f"normal@{a // 60}min", {k: (tt[a:a + 1200], v[a:a + 1200]) for k, (tt, v) in s.items()},
                 t[a:a + 1200], lab[a:a + 1200]))
for p in sorted(D.glob("*/*.csv")):
    if p.parent.name != "anomaly-free":
        t, s, lab = load(p)
        runs.append((t[0], f"{p.parent.name}/{p.stem}", s, t, lab))
runs.sort(key=lambda r: r[0])

hist, sigs, res, quiet = [], [], [], []
for _t0, name, series, t, lab in runs:
    feats = learned.features(series, int(t[0]))
    if len(hist) >= learned.MIN_HISTORY and name.startswith("normal"):  # commissioning: judged, always kept
        quiet.append(any(f["severity"] != "info" for f in learned.assess(hist[-10:], feats)["findings"]))
    if len(hist) >= learned.MIN_HISTORY and not name.startswith("normal"):
        out = learned.assess(hist[-10:], feats)
        learned.mark_recurring(out["findings"], sigs[-10:][::-1])
        sigs.append(learned.signature(out["findings"]))
        fs = [f for f in out["findings"] if f["t"] is not None and f["kind"] in learned.KINDS]
        bad = lab > 0
        a = int(np.argmax(bad)) if bad.any() else None
        def in_fault(f, bad=bad):
            return bad[min(int(f["t"]), len(bad) - 1)]

        real = [f for f in fs if f["severity"] != "info"]
        rec = [f for f in fs if f.get("recurring")]
        hitf = next((f for f in real if in_fault(f)), None)
        res.append({"run": name, "fault": a is not None, "caught": hitf is not None,
                    "shift": out["learned"].get("shift"),
                    "recurring": hitf is None and any(in_fault(f) for f in rec),
                    "false": sum(1 for f in real if not in_fault(f)),
                    "early": sum(1 for f in real if a is None or f["t"] < a),
                    "delay": (int(hitf["t"]) - a) if hitf is not None else None,
                    "top": (hitf or (real or [{"text": ""}])[0])["text"][:150]})
        if real:
            continue  # flagged: never joins the normal
    hist.append(feats)

faults = [r for r in res if r["fault"]]
caught = sum(r["caught"] for r in faults)
print(f"SKAB: {len(faults)} fault experiments, caught {caught} ({caught / len(faults):.0%}), "
      f"found-but-recurring {sum(r['recurring'] for r in faults)}, "
      f"median delay {np.median([r['delay'] for r in faults if r['caught']] or [np.nan]):.0f} s, "
      f"runs with false alarms {sum(r['false'] > 0 for r in res)}/{len(res)} "
      f"(before the fault: {sum(r['early'] > 0 for r in res)}, rest = after the labelled end); "
      f"anomaly-free runs flagged {sum(quiet)}/{len(quiet)}")
for r in res:
    print(f"  {r['run']:10s} {'CAUGHT' if r['caught'] else 'recur ' if r['recurring'] else 'missed'} "
          f"shift {r['shift']} delay {r['delay']} false {r['false']} | {r['top'][:90]}")
