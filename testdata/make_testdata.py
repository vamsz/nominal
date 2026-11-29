"""UNIT-TEST FIXTURES ONLY (never product/demo data): spec-valid synthetic files with known values, so parser
and check math can be asserted exactly. Real data lives in testdata/real/.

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


T0 = 1_767_225_600.0  # 2026-01-01 UTC, wall-clock start for tlog/CAN logs


def make_tlog(path: Path, seconds: float):
    """MAVLink telemetry log: each record = big-endian uint64 µs unix time + raw MAVLink v2 packet."""
    from pymavlink.dialects.v20 import common as mav

    m = mav.MAVLink(None, srcSystem=1, srcComponent=1)
    with open(path, "wb") as f:
        for i in range(int(seconds * 10)):  # 10 Hz
            t = i / 10
            msgs = [m.attitude_encode(int(t * 1000), 0.1 * math.sin(t), 0.05 * math.cos(t), t / 100, 0, 0, 0),
                    m.global_position_int_encode(int(t * 1000), 285_000_000, 772_000_000,
                                                 int(min(t, 30) * 2000), int(min(t, 30) * 2000), 0, 0, 0, 0)]
            if i % 10 == 0:
                msgs.append(m.heartbeat_encode(2, 12, 81, 4, 4))
            for msg in msgs:
                f.write(struct.pack(">Q", int((T0 + t) * 1e6)) + msg.pack(m))


DBC = """VERSION ""

BU_: ECU

BO_ 256 MotorStatus: 8 ECU
 SG_ ChamberPressure : 0|16@1+ (0.01,0) [0|655.35] "bar" ECU
 SG_ Thrust : 16|16@1+ (0.1,0) [0|6553.5] "N" ECU
 SG_ NozzleTemp : 32|16@1- (0.1,-40) [-40|3000] "degC" ECU

BO_ 512 Battery: 4 ECU
 SG_ Voltage : 0|16@1+ (0.001,0) [0|65.535] "V" ECU
 SG_ Current : 16|16@1- (0.01,0) [-327.68|327.67] "A" ECU
"""


def _can_frames(seconds: float):
    import cantools

    db = cantools.database.load_string(DBC, "dbc")
    motor, batt = db.get_message_by_name("MotorStatus"), db.get_message_by_name("Battery")
    for i in range(int(seconds * 100)):  # 100 Hz motor, 10 Hz battery
        t = i / 100
        burn = 1.0 if 1 <= t <= 4 else 0.0
        yield T0 + t, motor.frame_id, motor.encode({"ChamberPressure": 45 * burn, "Thrust": 1200 * burn,
                                                    "NozzleTemp": 20 + 900 * burn})
        if i % 10 == 0:
            yield T0 + t, batt.frame_id, batt.encode({"Voltage": 24.0 - t * 0.01, "Current": 3.5})


def make_candump(path: Path, seconds: float):
    """Linux `candump -l` format: (unix.us) can0 ID#HEXDATA"""
    with open(path, "w") as f:
        for t, fid, data in _can_frames(seconds):
            f.write(f"({t:.6f}) can0 {fid:03X}#{data.hex().upper()}\n")


def make_blf(path: Path, seconds: float):
    import can

    with can.BLFWriter(str(path)) as w:
        for t, fid, data in _can_frames(seconds):
            w.on_message_received(can.Message(timestamp=t, arbitration_id=fid, data=data, is_extended_id=False))


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    make_ulog(OUT / "flight.ulg", secs)
    make_csv(OUT / "flight.csv", secs)
    make_tlog(OUT / "flight.tlog", secs)
    make_candump(OUT / "motor.log", secs)
    make_blf(OUT / "motor.blf", secs)
    (OUT / "motor.dbc").write_text(DBC)
    print("wrote flight.ulg flight.csv flight.tlog motor.log motor.blf motor.dbc to", OUT)
