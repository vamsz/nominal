"""Modern ArduPilot (4.x) logs several sensors under one message type with an instance column: IMU I=0,1, EKF3 cores
XKF1 C=0,1. Each instance must be its own channel, or two sensors interleave into one zig-zag line. Real data: PinPoint
ArduPlane 4.6.2 VTOL flight (Zenodo 23214783, CC BY 4.0), first 4 MiB. Expected values from the independent byte
walker."""
import numpy as np
import pytest
from test_dataflash import REAL, walk

from app import parsers

BIN = REAL / "ardupilot_vtol_pinpoint_f01.bin"


@pytest.fixture(scope="module")
def ref():
    return walk(BIN, keep=("IMU", "XKF1", "GPS"))[1]


@pytest.fixture(scope="module")
def chans():
    return {c.name: c for c in parsers.parse(str(BIN), "dataflash")}


@pytest.mark.parametrize("msg,key,col", [("IMU", "I", "AccX"), ("IMU", "I", "GyrZ"), ("XKF1", "C", "VN")])
def test_each_instance_is_its_own_channel(chans, ref, msg, key, col):
    for inst in (0, 1):
        want = [r[col] for r in ref[msg] if r[key] == inst]
        name = f"{msg}.{col}" if inst == 0 else f"{msg}[{inst}].{col}"  # instance 0 keeps the plain name (like ULog)
        assert len(want) > 500
        np.testing.assert_allclose(chans[name].v, want, rtol=0, atol=1e-6)
        assert (np.diff(chans[name].t_ns) > 0).all(), name  # one sensor per line: time never goes back
    assert f"{msg}.{key}" not in chans  # the instance number is the channel, not a signal


def test_units_from_fmtu(chans):
    assert chans["IMU.AccX"].unit == "m/s²" and chans["IMU.GyrX"].unit == "rad/s"
    assert chans["GPS.Lat"].unit == "deg" and chans["BARO.Press"].unit == "Pa" and chans["BARO.Temp"].unit == "°C"


def test_gps_time_is_utc(chans, ref):
    g = next(r for r in ref["GPS"] if r["GWk"] > 0)
    utc = 315964800 + g["GWk"] * 604800 + g["GMS"] / 1000 - 18
    assert utc == pytest.approx(1783253289, abs=60)  # 2026-07-05 12:08 UTC, as the dataset README says
    assert parsers.metadata(str(BIN), "dataflash")["utc_offset_ns"] == 0


def test_no_gps_week_no_utc_claim(tmp_path):
    """The same real log cut before its first GPS week: times are boot seconds, so no claim they are UTC."""
    head = tmp_path / "head.bin"
    head.write_bytes(BIN.read_bytes()[:4600])
    chans = list(parsers.parse(str(head), "dataflash"))
    assert chans and max(c.t_ns.max() for c in chans) < 3600e9
    assert "utc_offset_ns" not in parsers.metadata(str(head), "dataflash")
