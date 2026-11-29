import sys
from pathlib import Path

import numpy as np
import pytest

from app import parsers

TESTDATA = Path(__file__).resolve().parents[2] / "testdata"
sys.path.insert(0, str(TESTDATA))
import make_testdata  # noqa: E402


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    make_testdata.make_ulog(d / "flight.ulg", 60)
    make_testdata.make_csv(d / "flight.csv", 60)
    return d


def test_detect():
    assert parsers.detect("Flight_07.ULG") == "ulog"
    assert parsers.detect("run.csv") == "csv"
    assert parsers.detect("video.mp4") is None
    assert parsers.detect("noext") is None


def test_csv(files):
    chans = {c.name: c for c in parsers.parse(str(files / "flight.csv"), "csv")}
    assert set(chans) == {"altitude", "airspeed"}  # string column "mode" is not a channel
    assert chans["altitude"].unit == "m" and chans["airspeed"].unit == "m/s"
    alt = chans["altitude"]
    assert len(alt.t_ns) == len(alt.v) == 3000
    assert alt.t_ns[1] - alt.t_ns[0] == 20_000_000  # 50 Hz
    assert alt.v.max() == pytest.approx(60.0)


def test_csv_iso_time_and_blanks(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("timestamp,pc (bar)\n2026-01-01T00:00:00Z,1.5\n2026-01-01T00:00:00.5Z,\n2026-01-01T00:00:01Z,2\n")
    (c,) = parsers.parse(str(p), "csv")
    assert c.name == "pc" and c.unit == "bar"
    assert list(c.v) == [1.5, 2.0]
    assert c.t_ns[1] - c.t_ns[0] == 1_000_000_000


def test_csv_bad_time_reports_line(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("t,a\n0,1\nbanana,2\n")
    with pytest.raises(ValueError, match="line 3"):
        list(parsers.parse(str(p), "csv"))


def test_ulog(files):
    chans = {c.name: c for c in parsers.parse(str(files / "flight.ulg"), "ulog")}
    assert set(chans) == {"vehicle_local_position.x", "vehicle_local_position.y", "vehicle_local_position.z",
                          "vehicle_local_position.vz", "battery_status.voltage_v", "battery_status.remaining"}
    z = chans["vehicle_local_position.z"]
    assert len(z.t_ns) == 6000  # 100 Hz × 60 s
    assert z.t_ns[1] - z.t_ns[0] == 10_000_000
    assert z.v.min() == pytest.approx(-60.0)
    assert np.allclose(chans["battery_status.voltage_v"].v[0], 16.8)


def test_tlog(tmp_path):
    p = tmp_path / "f.tlog"
    make_testdata.make_tlog(p, 20)
    chans = {c.name: c for c in parsers.parse(str(p), "tlog")}
    roll = chans["ATTITUDE.roll"]
    assert len(roll.v) == 200 and roll.unit == "rad"
    assert roll.t_ns[0] == int(make_testdata.T0 * 1e9)  # wall clock from tlog record header
    assert roll.t_ns[1] - roll.t_ns[0] == 100_000_000
    alt = chans["GLOBAL_POSITION_INT.relative_alt"]
    assert alt.unit == "mm" and alt.v.max() == 39800  # 2 m/s climb, last packet at 19.9 s
    assert len(chans["HEARTBEAT.custom_mode"].v) == 20


@pytest.mark.parametrize("fmt, maker, ext", [("candump", "make_candump", "log"), ("blf", "make_blf", "blf")])
def test_can_with_dbc(tmp_path, fmt, maker, ext):
    log, dbc = tmp_path / f"motor.{ext}", tmp_path / "motor.dbc"
    getattr(make_testdata, maker)(log, 6)
    dbc.write_text(make_testdata.DBC)
    assert parsers.detect(log.name) == fmt
    chans = {c.name: c for c in parsers.parse(str(log), fmt, str(dbc))}
    assert set(chans) == {"MotorStatus.ChamberPressure", "MotorStatus.Thrust", "MotorStatus.NozzleTemp",
                          "Battery.Voltage", "Battery.Current"}
    thrust = chans["MotorStatus.Thrust"]
    assert thrust.unit == "N" and len(thrust.v) == 600
    assert thrust.v.max() == pytest.approx(1200) and thrust.v.min() == 0
    assert chans["MotorStatus.NozzleTemp"].v.max() == pytest.approx(920)  # signed + offset decoded
    assert chans["Battery.Voltage"].unit == "V"


def test_can_without_dbc_fails_clearly(tmp_path):
    p = tmp_path / "m.log"
    make_testdata.make_candump(p, 1)
    with pytest.raises(ValueError, match="DBC"):
        list(parsers.parse(str(p), "candump"))
