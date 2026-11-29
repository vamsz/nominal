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
