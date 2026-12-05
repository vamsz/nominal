"""ESA-AD Mission1 (real satellite telemetry, labelled): each UTC day = one run; history = the 10 latest earlier days the
engine itself did not flag (as in the product). 1 feature window = 1 minute (time axis scaled by 60).
Scores: labelled 'Anomaly' events caught (a finding inside their interval), delay, false-alarm days (a finding on a
day with no labelled Anomaly or Rare Event)."""
import csv
import os
import pathlib
import sys
from datetime import UTC, datetime

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "api"))
from app import learned

D = pathlib.Path(os.environ.get("ESA_M1_DIR", "K:/redline-tools/data/esa-ad/m1"))  # Zenodo 12528696 via esa_convert.py
SCALE = int(os.environ.get("ESA_WINDOW_S", "60"))  # real seconds per feature window
FC = D / ("feat" if SCALE == 60 else f"feat{SCALE}")
FC.mkdir(exist_ok=True)
DAY = 86_400 * 10**9

Y0, Y1 = int(sys.argv[1]) if len(sys.argv) > 1 else 2001, int(sys.argv[2]) if len(sys.argv) > 2 else 2004


def ns(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1e9)


chans = {p.stem: np.load(p) for p in D.glob("channel_*.npz")}
chans = {k: (z["t"], z["v"]) for k, z in chans.items()}
types = {r["ID"]: r["Category"] for r in csv.DictReader(open(D / "anomaly_types.csv"))}
events: dict[str, list] = {}
for r in csv.DictReader(open(D / "labels.csv")):
    events.setdefault(r["ID"], []).append((ns(r["StartTime"]), ns(r["EndTime"])))
ev = {k: (min(a for a, _ in v), max(b for _, b in v), types.get(k, "?")) for k, v in events.items()}


def day_feats(d0):
    f = FC / f"{d0}.npz"
    if f.exists():
        return learned.from_bytes(f.read_bytes())
    s = {}
    for name, (t, v) in chans.items():
        a, b = np.searchsorted(t, d0), np.searchsorted(t, d0 + DAY)
        if b - a >= 50:
            s[name] = (d0 + (t[a:b] - d0) // SCALE, v[a:b])
    run = learned.features(s, d0) if s else ([], np.zeros((0, 0), np.float32))
    f.write_bytes(learned.to_bytes(run))
    return run


start = ns(f"{Y0}-01-01T00:00:00Z")
end = ns(f"{Y1 + 1}-01-01T00:00:00Z")
hist: list = []
prep, prep_day = None, None  # the normal is relearned weekly (as a ground station would), not every day
flags = {}  # day -> list of (abs time ns, text)
sigs: list = []  # per assessed day, its finding signature (as the product reads from the last 10 runs)
for d0 in range(start - 10 * DAY, end, DAY):
    run = day_feats(d0)
    if not run[0]:
        continue
    if d0 >= start and len(hist) >= 3:
        if prep is None or d0 - prep_day >= 7 * DAY:
            prep, prep_day = learned.prepare(hist[-10:]), d0
        res = learned.assess(hist[-10:], run, prep)
        learned.mark_recurring(res["findings"], sigs[-10:][::-1])
        sigs.append(learned.signature(res["findings"]))
        fs = [f for f in res["findings"] if f["severity"] != "info" and f["t"] is not None]
        if fs:
            flags[d0] = [(d0 + int(f["t"] * SCALE * 1e9), f["text"][:160]) for f in fs]
            continue  # a flagged day never joins the normal
    hist.append(run)

anoms = {k: v for k, v in ev.items() if v[2] == "Anomaly" and start <= v[0] < end}
caught, delays = 0, []
for k, (a, b, _) in anoms.items():
    hits = [t for d, fs in flags.items() for t, _ in fs if a - 3600e9 <= t <= b]
    if hits:
        caught += 1
        delays.append(max(0, min(hits) - a) / 3600e9)
labelled_days = {d for d in flags for (a, b, _) in ev.values() if a < d + DAY and b > d}
fa = [d for d in flags if d not in labelled_days]
ndays = (end - start) // DAY
print(f"{Y0}-{Y1}: {ndays} days, labelled Anomaly events {len(anoms)}, caught {caught} "
      f"({caught / max(len(anoms), 1):.0%}), median delay {np.median(delays) if delays else None:.1f} h"
      if delays else f"{Y0}-{Y1}: anomalies {len(anoms)}, caught 0")
print(f"flagged days {len(flags)}, of which on labelled days {len(flags) - len(fa)}, false-alarm days {len(fa)} "
      f"({len(fa) / ndays * 30:.1f} per month)")
for d in list(flags)[:8]:
    print(" ", datetime.fromtimestamp(d / 1e9, UTC).date(), "labelled" if d in labelled_days else "FALSE",
          flags[d][0][1])
