"""`name [unit]` splitting must not eat array indices. Real data: pyulog's own ulog2csv export of the real PX4 flight
(sample.ulg) writes `gyro_rad[0]`, `gyro_rad[1]`, `gyro_rad[2]`; those are three axes, not one channel with unit "0"."""
import numpy as np
import pytest
from pyulog import ULog
from pyulog.ulog2csv import convert_ulog2csv
from test_live import _program, published  # noqa: F401
from test_runs import REAL, stores  # noqa: F401

from app import parsers


@pytest.mark.parametrize("label,expected", [
    ("accel_x [m/s²]", ("accel_x", "m/s²")), ("Pressure (Bar)", ("Pressure", "Bar")), ("temp (°C)", ("temp", "°C")),
    ("gyro_rad[0]", ("gyro_rad[0]", "")), ("reg(40001)", ("reg(40001)", "")), ("v [1.5]", ("v [1.5]", "")),
    ("rate [1/s]", ("rate", "1/s")), ("plain", ("plain", "")), ("alt []", ("alt", "")),
])
def test_split_unit(label, expected):
    assert parsers.split_unit(label) == expected


def test_ulog2csv_export_keeps_every_axis(tmp_path):
    convert_ulog2csv(str(REAL / "sample.ulg"), "sensor_combined", str(tmp_path), ",", None, None)
    chans = {c.name: c for c in parsers.parse(str(next(tmp_path.glob("*.csv"))), "csv")}
    ref = next(d for d in ULog(str(REAL / "sample.ulg"), ["sensor_combined"]).data_list).data
    for axis in range(3):
        c = chans[f"gyro_rad[{axis}]"]
        assert c.unit == "" and len(c.v) == len(ref["timestamp"])
        np.testing.assert_allclose(c.v, ref[f"gyro_rad[{axis}]"], rtol=1e-6)


def test_push_keeps_indexed_fields_apart(client, as_user, org, stores, published):  # noqa: F811
    imu = {c.name: c for c in parsers.parse(str(REAL / "sample_imu.csv"), "csv")}
    lead, pid = _program(client, as_user, org)
    rid = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "IMU"}, headers=lead).json()["id"]
    pts = [{"t_ns": int(imu["gyro_x"].t_ns[i]), "values": {"gyro[0]": float(imu["gyro_x"].v[i]),
                                                           "gyro[1]": float(imu["gyro_y"].v[i])}} for i in range(20)]
    assert client.post(f"/live/{rid}/write", json=pts, headers=lead).json()["accepted"] == 40
    got = {c["name"]: c for c in client.get(f"/runs/{rid}", headers=lead).json()["channels"]}
    assert set(got) == {"gyro[0]", "gyro[1]"}
    assert got["gyro[1]"]["v_max"] == pytest.approx(float(imu["gyro_y"].v[:20].max()))
