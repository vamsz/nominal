"""Parsers against real recordings only (testdata/real, fetched + SHA-pinned by testdata/fetch_real.py).
Expected values were read from the source files with the vendors' own tools (pyulog, pymavlink, python-can)."""

from pathlib import Path

import numpy as np
import pytest

from app import parsers

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real"
DBC = str(REAL / "j1939_demo.dbc")


def test_detect():
    assert parsers.detect("Flight_07.ULG") == "ulog"
    assert parsers.detect("run.csv") == "csv"
    assert parsers.detect("sortie.tlog") == "tlog"
    assert parsers.detect("truck.log") == "candump" and parsers.detect("truck.blf") == "blf"
    assert parsers.detect("GOPR0001.mp4") == "gopro"  # camera MP4 with GPMF telemetry
    assert parsers.detect("noext") is None


def test_csv_real_px4_imu_export():
    """sensor_combined of a real PX4 log exported to CSV (pyulog ulog2csv layout): 17,070 rows at ~250 Hz."""
    chans = {c.name: c for c in parsers.parse(str(REAL / "sample_imu.csv"), "csv")}
    assert set(chans) == {"accel_x", "accel_y", "accel_z", "gyro_x", "gyro_y", "gyro_z"}
    z = chans["accel_z"]
    assert z.unit == "m/s²" and chans["gyro_x"].unit == "rad/s"
    assert len(z.v) == 17070 and z.t_ns[0] == 112_614_307_000
    assert z.v.min() == pytest.approx(-14.108567) and z.v.max() == pytest.approx(-6.247772)


def test_csv_raw_ulog2csv_timestamp_is_microseconds():
    """pyulog's ulog2csv output as-is: `timestamp` column is boot µs, not seconds. Times must equal the ULog's."""
    chans = {c.name: c for c in parsers.parse(str(REAL / "sample_sensor_combined_0.csv"), "csv")}
    ulog = {c.name: c for c in parsers.parse(str(REAL / "sample.ulg"), "ulog")}
    z, uz = chans["accelerometer_m_s2[2]"], ulog["sensor_combined.accelerometer_m_s2[2]"]
    assert np.array_equal(z.t_ns, uz.t_ns) and np.allclose(z.v, uz.v)


def test_csv_matches_ulog_it_came_from():
    csv_z = {c.name: c for c in parsers.parse(str(REAL / "sample_imu.csv"), "csv")}["accel_z"]
    ulog = {c.name: c for c in parsers.parse(str(REAL / "sample.ulg"), "ulog")}
    ulog_z = ulog["sensor_combined.accelerometer_m_s2[2]"]
    assert np.array_equal(csv_z.t_ns, ulog_z.t_ns) and np.allclose(csv_z.v, ulog_z.v)


def test_csv_bad_time_reports_line(tmp_path):
    lines = (REAL / "sample_imu.csv").read_text(encoding="utf-8").splitlines()[:3]
    lines[2] = "not-a-time," + lines[2].split(",", 1)[1]  # corrupt one timestamp of the real file
    p = tmp_path / "x.csv"
    p.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(ValueError, match="line 3"):
        list(parsers.parse(str(p), "csv"))


def test_ulog_real_px4_flight():
    chans = {c.name: c for c in parsers.parse(str(REAL / "sample.ulg"), "ulog")}
    assert len(chans) == 288
    z = chans["vehicle_local_position.z"]
    assert z.unit == "m" and len(z.v) == 678 and z.t_ns[0] == 112_571_708_000
    acc = chans["sensor_combined.accelerometer_m_s2[2]"]
    assert len(acc.v) == 17070 and acc.unit == "m/s²"
    assert not any("timestamp" in n for n in chans)  # time bookkeeping is not a signal


def test_ulog_derived_attitude_round_trips_real_quaternions():
    """roll/pitch/yaw (deg) derived from the real vehicle_attitude.q must rebuild the same rotation."""
    from pyulog import ULog

    d = ULog(str(REAL / "sample.ulg"), ["vehicle_attitude"]).data_list[0].data
    q = np.column_stack([d[f"q[{i}]"] for i in range(4)])
    chans = {c.name: c for c in parsers.parse(str(REAL / "sample.ulg"), "ulog")}
    r, p, y = (np.radians(chans[f"vehicle_attitude.{a}_deg"].v) for a in ("roll", "pitch", "yaw"))
    cr, sr, cp, sp, cy, sy = np.cos(r / 2), np.sin(r / 2), np.cos(p / 2), np.sin(p / 2), np.cos(y / 2), np.sin(y / 2)
    rebuilt = np.column_stack([cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy,
                               cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy])
    assert np.allclose(np.abs(np.sum(rebuilt * q, axis=1)), 1, atol=1e-5)  # same rotation (q ≡ -q)
    assert chans["vehicle_attitude.roll_deg"].unit == "deg"


def test_tlog_real_ardusub_vehicle():
    """Real ArduSub (UUV) telemetry: wall-clock per packet, ROV lying on its side on the bench (roll ≈ -90°)."""
    chans = {c.name: c for c in parsers.parse(str(REAL / "ardusub_bench.tlog"), "tlog")}
    assert len(chans) == 220
    roll = chans["ATTITUDE.roll"]
    assert roll.unit == "rad" and len(roll.v) == 36
    assert roll.t_ns[0] == 1_632_843_970_046_770_688  # 2021-09-28, from the tlog record header
    assert np.degrees(roll.v).mean() == pytest.approx(-88.6, abs=0.5)
    assert chans["SCALED_PRESSURE.press_abs"].unit == "hPa"
    assert chans["SCALED_PRESSURE.press_abs"].v.mean() == pytest.approx(1014.0, abs=0.2)  # sea-level air on the bench
    assert set(chans["HEARTBEAT.custom_mode"].v) == {19.0}  # ArduSub MANUAL
    assert set(chans["sys255.HEARTBEAT.type"].v) == {6.0}  # the ground station (MAV_TYPE_GCS) kept apart


@pytest.mark.parametrize("name, fmt, rpm_max, kmh_max, n_rpm", [
    ("kenworth_t660_drive.log", "candump", 1791.25, 54.6875, 41156),
    ("kenworth_t660_60s.blf", "blf", 1520.0, 41.421875, 6000),
])
def test_can_real_j1939_truck(name, fmt, rpm_max, kmh_max, n_rpm):
    """Real J1939 bus of a 2015 Kenworth T660, decoded with the SAE J1939 DBC by PGN (any source address);
    'not available' (0xFF..) values are dropped, never plotted."""
    chans = {c.name: c for c in parsers.parse(str(REAL / name), fmt, DBC)}
    assert set(chans) == {"EEC1.EngineSpeed", "CCVS1.WheelBasedVehicleSpeed"}  # CCVS from SA 49 is all 'n/a'
    rpm, kmh = chans["EEC1.EngineSpeed"], chans["CCVS1.WheelBasedVehicleSpeed"]
    assert rpm.unit == "rpm" and kmh.unit == "km/h"
    assert len(rpm.v) == n_rpm and rpm.v.min() == 568.5 and rpm.v.max() == rpm_max  # idle → shifting
    assert kmh.v.min() == 0 and kmh.v.max() == kmh_max
    assert np.median(np.diff(rpm.t_ns)) == pytest.approx(10e6, rel=0.05)  # EEC1 broadcasts at 100 Hz


def test_j1939_pgn():
    assert parsers.j1939_pgn(0x0CF00400) == 61444  # EEC1 from engine (PDU2)
    assert parsers.j1939_pgn(0x18FEF100) == 65265  # CCVS1
    assert parsers.j1939_pgn(0x18EA00F9) == 0xEA00  # request (PDU1): destination byte is not part of the PGN


def test_can_without_dbc_fails_clearly():
    with pytest.raises(ValueError, match="DBC"):
        list(parsers.parse(str(REAL / "kenworth_t660_drive.log"), "candump"))


def test_ulog_stream_metadata_equals_separate_read():
    """Ingest takes ULog metadata from the log it already parsed (one file read instead of two): same result."""
    path = str(REAL / "px4_v6x_hexa_flight.ulg")
    meta: dict = {}
    n = sum(len(c.v) for c in parsers.parse_stream(path, "ulog", meta=meta))
    assert n > 0 and meta == parsers.metadata(path, "ulog")
    assert meta["utc_offset_ns"] > 0 and meta["params"] > 0
