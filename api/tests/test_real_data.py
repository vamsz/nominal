"""Real PX4 hardware logs (testdata/real: pyulog test data + a public PX4 Flight Review flight) through parser,
ingest and checks."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_runs import _setup, stores  # noqa: F401

from app import parsers, worker

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real"
FLIGHT = REAL / "sample.ulg"
HEXA = REAL / "px4_v6x_hexa_flight.ulg"  # Pixhawk 6X hexarotor, review.px4.io


def test_real_flight_parses_with_units_and_no_bookkeeping_fields():
    chans = {c.name: c for c in parsers.parse(str(FLIGHT), "ulog")}
    assert len(chans) > 200
    assert not [n for n in chans if "timestamp" in n]  # time bookkeeping is not a signal
    assert chans["sensor_combined.accelerometer_m_s2[2]"].unit == "m/s²"
    assert chans["sensor_combined.gyro_rad[0]"].unit == "rad/s"
    assert chans["vehicle_local_position.z"].unit == "m"
    assert chans["vehicle_local_position.vz"].unit == "m/s"
    assert 170 < (max(c.t_ns.max() for c in chans.values()) - min(c.t_ns.min() for c in chans.values())) / 1e9 < 190


def test_real_metadata_and_events():
    meta = parsers.metadata(str(FLIGHT), "ulog")
    assert meta["info"]["ver_hw"] == "AUAV_X21" and meta["info"]["sys_name"] == "PX4"
    assert any("no barometer found" in e["text"] and e["level"] == "ERROR" for e in meta["events"])
    from pyulog import ULog

    hexa = parsers.metadata(str(HEXA), "ulog")
    assert hexa["info"]["ver_hw"] == "PX4_FMU_V6X"
    start = datetime.fromtimestamp((ULog(str(HEXA)).start_timestamp * 1000 + hexa["utc_offset_ns"]) / 1e9, UTC)
    assert start.strftime("%Y-%m-%d %H:%M") == "2026-11-27 08:51"  # same as Flight Review's listing (GPS time)


def test_real_flight_end_to_end(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead,
                      files={"file": ("sample.ulg", FLIGHT.read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    r = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert r["status"] == "ready", r["error"]
    assert r["info"]["ver_hw"] == "AUAV_X21"
    assert r["events"] and 0 <= r["events"][0]["t"] <= r["duration_s"]
    acc = next(c for c in r["channels"] if c["name"] == "sensor_combined.accelerometer_m_s2[2]")
    assert acc["unit"] == "m/s²" and -14.5 < acc["v_min"] < acc["v_max"] < -6

    # real-world IMU checks on a handled vehicle: z-accel stays within ±1 g of gravity (pass), but a tight
    # "stationary" band (±0.5 m/s²) is violated by the handling motion (fail, with the violation window)
    plan = client.post(f"/programs/{pid}/test-plans", json={"name": "IMU bench check"}, headers=lead).json()
    for code, lo, hi in (("TP-1G", -19.62, 0.0), ("TP-STILL", -10.31, -9.31)):
        client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={"scope": "program", 
            "code": code, "title": "Accel Z band", "limits": [
                {"channel": "sensor_combined.accelerometer_m_s2[2]", "kind": "range", "lo": lo, "hi": hi}]})
    worker.refresh(stores.queued[-1])
    res = {c["test_point"]: c for c in client.get(f"/runs/{run['id']}/checks", headers=lead).json()}
    assert res["TP-1G"]["passed"] is True
    assert res["TP-STILL"]["passed"] is False
    assert res["TP-STILL"]["observed"] in (pytest.approx(acc["v_min"]), pytest.approx(acc["v_max"]))
    assert 0 <= res["TP-STILL"]["t0"] <= res["TP-STILL"]["t1"] <= r["duration_s"]
