"""Generate synthetic but spec-valid test files: flight.ulg (PX4 ULog v1) and flight.csv.

    python testdata/make_testdata.py [seconds]     # default 60 s; use e.g. 3600 for a big ULog
"""

import math
import struct
import sys
from pathlib import Path

OUT = Path(__file__).parent


def _msg(kind: bytes, payload: bytes) -> bytes:
    return struct.pack("<HB", len(payload), kind[0]) + payload


def make_ulog(path: Path, seconds: float):
    topics = {  # msg_id: (name, format, rate_hz, fields-fn)
        0: ("vehicle_local_position", "uint64_t timestamp;float x;float y;float z;float vz;", 100,
            lambda t: (20 * math.cos(t / 10), 20 * math.sin(t / 10), -min(t, 30) * 2, -2.0 if t < 30 else 0.0)),
        1: ("battery_status", "uint64_t timestamp;float voltage_v;float remaining;", 10,
            lambda t: (16.8 - t * 0.004, max(0.0, 1 - t / 1800))),
    }
    with open(path, "wb") as f:
        f.write(b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 0))
        f.write(_msg(b"B", bytes(40)))  # flag bits: no compat/incompat flags, no appended data
        for name, fmt, _, _ in topics.values():
            f.write(_msg(b"F", f"{name}:{fmt}".encode()))
        for mid, (name, *_rest) in topics.items():
            f.write(_msg(b"A", struct.pack("<BH", 0, mid) + name.encode()))
        events = sorted((round(i * 1e6 / rate), mid) for mid, (_, _, rate, _) in topics.items()
                        for i in range(int(seconds * rate)))
        for t_us, mid in events:
            vals = topics[mid][3](t_us / 1e6)
            f.write(_msg(b"D", struct.pack("<HQ" + "f" * len(vals), mid, t_us, *vals)))


def make_csv(path: Path, seconds: float):
    with open(path, "w", newline="") as f:
        f.write("time,altitude [m],airspeed (m/s),mode\n")
        for i in range(int(seconds * 50)):
            t = i / 50
            f.write(f"{t:.3f},{min(t, 30) * 2:.3f},{12 + math.sin(t):.4f},{'CLIMB' if t < 30 else 'CRUISE'}\n")


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    make_ulog(OUT / "flight.ulg", secs)
    make_csv(OUT / "flight.csv", secs)
    print("wrote", OUT / "flight.ulg", OUT / "flight.csv")
