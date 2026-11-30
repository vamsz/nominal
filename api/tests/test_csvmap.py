"""Mapping Wizard + lab templates on real lab exports: SNU HANARO's KNSB static fire (2025-02-20) — a headerless,
transposed load-cell log and a ';' pressure logger with local datetimes. Neither reads with the plain CSV reader."""

import json

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import csvmap, worker

THRUST, PRESSURE = REAL / "hanaro_knsb_250220_thrust_raw.csv", REAL / "hanaro_knsb_250220_pressure_raw.csv"
# The team's own calibration (examples/config.xlsx + global_config.py): gain = 1 + 49.4 kΩ / 200.4 Ω, 3 mV/V,
# 11.94 V excitation, 500 kgf load cell → N per amplifier volt.
N_PER_V = (1000 / (1 + 49400 / 200.4)) / 3 / 11.94 * (500 * 9.80665)


def test_guess_transposed_headerless_thrust_log():
    g = csvmap.guess(THRUST.read_bytes()[:csvmap.HEAD])
    m = g["mapping"]
    assert m["orientation"] == "rows" and not m["header"] and m["delimiter"] == ","
    assert m["time_index"] == 0 and m["time_format"] == "s"
    assert [c["index"] for c in m["columns"]] == [1] and g["sample"][0] == ["0.4855020046234131", "0.17578125"]
    assert not g["auto_ok"]


def test_guess_semicolon_logger_with_units():
    g = csvmap.guess(PRESSURE.read_bytes()[:csvmap.HEAD])
    m = g["mapping"]
    assert m["delimiter"] == ";" and m["header"] and m["time_format"] == "datetime"
    assert [(c["name"], c["unit"]) for c in m["columns"]] == [
        ("Battery Level", "%"), ("5600 Pressure", "Bar"), ("5600 Temperature", "°C")]
    assert not g["auto_ok"]  # local clock without a zone: someone has to say which zone
    assert csvmap.guess((REAL / "sample_imu.csv").read_bytes())["auto_ok"]  # the plain layout needs no wizard


def test_wizard_mapping_ingests_calibrated_thrust(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    mapping = {**csvmap.guess(THRUST.read_bytes()[:csvmap.HEAD])["mapping"],
               "columns": [{"index": 1, "name": "Thrust", "unit": "N", "scale": N_PER_V}]}
    r = client.post(f"/programs/{pid}/runs", files={"file": (THRUST.name, THRUST.read_bytes())},
                    data={"mapping": json.dumps(mapping)}, headers=lead)
    assert r.status_code == 201, r.text
    worker.ingest(stores.queued[0])
    d = client.get(f"/runs/{r.json()['id']}", headers=lead).json()
    assert d["status"] == "ready", d["error"]
    (ch,) = d["channels"]
    assert ch["name"] == "Thrust" and ch["unit"] == "N" and ch["sample_count"] == 31574
    assert ch["v_max"] == pytest.approx(4.2041015625 * N_PER_V, rel=1e-9)  # ≈ 2.3 kN peak
    assert d["duration_s"] == pytest.approx(206.3458 - 0.4855, abs=1e-3)


def test_lab_template_applies_to_the_next_file_automatically(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    raw = PRESSURE.read_bytes()
    pv = client.post(f"/programs/{pid}/csv/preview", files={"file": (PRESSURE.name, raw)}, headers=lead).json()
    assert pv["template"] is None
    mapping = {**pv["mapping"], "utc_offset_min": 540,  # the logger ran on Korean local time (UTC+9)
               "columns": [{"index": 2, "name": "Chamber pressure", "unit": "bar"}]}
    t = client.post(f"/programs/{pid}/csv-templates", json={"name": "HANARO pressure logger",
                                                            "signature": pv["signature"], "mapping": mapping},
                    headers=lead)
    assert t.status_code == 201, t.text
    again = client.post(f"/programs/{pid}/csv/preview", files={"file": ("next_test.csv", raw)}, headers=lead).json()
    assert again["template"]["name"] == "HANARO pressure logger"

    # no mapping sent: the template applies on its own
    run = client.post(f"/programs/{pid}/runs", files={"file": ("KNSB_next.csv", raw)}, headers=lead).json()
    worker.ingest(stores.queued[0])
    d = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert d["status"] == "ready", d["error"]
    assert [c["name"] for c in d["channels"]] == ["Chamber pressure"]
    assert d["started_at_utc"].startswith("2025-01-18T10:33:06.564")  # 19:33:06.564 KST

    ana = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert client.get(f"/programs/{pid}/csv-templates", headers=ana).status_code == 200
    assert client.post(f"/programs/{pid}/csv-templates", json={"name": "x", "signature": pv["signature"],
                                                               "mapping": mapping}, headers=ana).status_code == 403
    assert client.post(f"/programs/{pid}/csv-templates", json={"name": "HANARO pressure logger",
                                                               "signature": pv["signature"], "mapping": mapping},
                       headers=lead).status_code == 409
    assert client.delete(f"/programs/{pid}/csv-templates/{t.json()['id']}", headers=lead).status_code == 204


def test_bad_mapping_is_rejected(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    r = client.post(f"/programs/{pid}/runs", files={"file": (THRUST.name, THRUST.read_bytes())},
                    data={"mapping": json.dumps({"columns": []})}, headers=lead)
    assert r.status_code == 422
