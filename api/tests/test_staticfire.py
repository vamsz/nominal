"""Static Fire on real firings: SNU HANARO's KNSB motor (raw load cell + separate pressure logger, 2025-02-20), checked
against the team's own processed results; and two Tripoli Motor Testing stand tests of one AeroTech I284W (1997, 1999)
for motor-to-motor compare."""

import csv
import json

import numpy as np
import pytest
from test_csvmap import N_PER_V, PRESSURE, THRUST
from test_runs import REAL, _setup, stores  # noqa: F401

from app import csvmap, parsers, staticfire, worker


def oracle(name: str) -> tuple[np.ndarray, np.ndarray]:
    rows = list(csv.reader(open(REAL / name, encoding="utf-8")))[1:]
    d = np.array([[float(x) for x in r] for r in rows if r])
    return d[:, 0], d[:, 1]


def test_tmt_curves_match_the_i284_certification_class():
    for year in (1997, 1999):
        c = next(parsers.parse_rasp(str(REAL / f"tmt_aerotech_i284w_{year}.eng")))
        b = staticfire.burn(c.t_ns / 1e9, c.v)
        assert 320 < b["total_impulse_ns"] <= 640  # an I motor (320–640 N·s)
        assert staticfire.motor_class(b["total_impulse_ns"], b["avg_thrust_n"]).split()[1].startswith("I")
    info = parsers.metadata(str(REAL / "tmt_aerotech_i284w_1997.eng"), "rasp")["info"]
    assert info["motor"] == "I284W" and info["propellant_kg"] == "0.3136"


def test_motor_class_boundaries():
    assert staticfire.motor_class(2.5, 1).endswith("A1") and staticfire.motor_class(640, 300).startswith("100% I")
    assert staticfire.motor_class(641, 300).split()[1].startswith("J")


def _ingest(client, lead, pid, stores, path, mapping=None):  # noqa: F811
    r = client.post(f"/programs/{pid}/runs", files={"file": (path.name, path.read_bytes())},
                    data={"mapping": json.dumps(mapping)} if mapping else {}, headers=lead)
    assert r.status_code == 201, r.text
    worker.ingest(stores.queued[-1])
    return r.json()["id"]


def test_hanaro_firing_matches_the_teams_own_results(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    g = csvmap.guess(THRUST.read_bytes()[:csvmap.HEAD])["mapping"]
    thrust = _ingest(client, lead, pid, stores, THRUST,
                     {**g, "columns": [{"index": 1, "name": "Thrust", "unit": "N", "scale": N_PER_V}]})
    gp = csvmap.guess(PRESSURE.read_bytes()[:csvmap.HEAD])["mapping"]
    press = _ingest(client, lead, pid, stores, PRESSURE,
                    {**gp, "utc_offset_min": 540, "columns": [{"index": 2, "name": "Chamber pressure", "unit": "bar"}]})

    a = client.get(f"/runs/{thrust}/static-fire?pressure_run={press}", headers=lead).json()
    m = a["metrics"]
    t, f = oracle("hanaro_knsb_250220_thrust_result.csv")
    their_impulse = float(np.sum((f[1:] + f[:-1]) * np.diff(t)) / 2)  # 6411.1 N·s
    assert m["total_impulse_ns"] == pytest.approx(their_impulse, rel=0.005)
    assert m["peak_thrust_n"] == pytest.approx(f.max(), rel=0.02)  # they low-pass at 30 Hz; we report raw peak
    assert 3.9 < m["burn_time_s"] < 4.35 and m["motor_class"].split()[1].startswith("M")
    assert m["baseline_n"] == pytest.approx(86.4, abs=1)  # the stand's tare is removed
    pz = a["pressure"]
    _, p = oracle("hanaro_knsb_250220_pressure_result.csv")
    assert pz["aligned_by"] == "ignition rise" and pz["peak"] == pytest.approx(p.max(), rel=0.02)  # ~46 bar
    assert a["psd"]["fs_hz"] == pytest.approx(150, rel=0.1) and len(a["psd"]["f"]) == len(a["psd"]["p"])
    assert [k["name"].split()[0] for k in a["checks"]] == ["Burn", "Thrust", "Ringing"]
    assert a["checks"][1]["passed"]  # returns to baseline after burnout

    rep = client.get(f"/runs/{thrust}/static-fire/report?pressure_run={press}", headers=lead)
    assert rep.status_code == 200 and "Static fire report" in rep.text and a["sha256"] in rep.text


def test_motor_to_motor_compare(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    ids = [_ingest(client, lead, pid, stores, REAL / f"tmt_aerotech_i284w_{y}.eng") for y in (1997, 1999)]
    out = client.get(f"/programs/{pid}/static-fire/compare?runs={','.join(ids)}", headers=lead).json()
    assert [o["run"] for o in out] == ["tmt_aerotech_i284w_1997", "tmt_aerotech_i284w_1999"]
    i97, i99 = (o["metrics"]["total_impulse_ns"] for o in out)
    assert abs(i97 - i99) / i99 < 0.03  # same motor, two firings two years apart: impulse within 3 %
    assert out[0]["metrics"]["peak_thrust_n"] > out[1]["metrics"]["peak_thrust_n"]  # 1997 peaked higher
    assert all(o["curve"]["t"][0] <= 0 for o in out)  # t = 0 at each motor's own ignition
    other = as_user("other-org", "x", "program_lead")
    assert client.get(f"/programs/{pid}/static-fire/compare?runs={ids[0]}", headers=other).status_code == 404
