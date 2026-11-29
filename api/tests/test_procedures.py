"""Procedures on real recordings: a yard braking trial annotated onto the real Kenworth T660 drive (step windows
from what the truck actually did), and live execution on a feed streaming the same real J1939 data."""

import time

import numpy as np
import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import live, worker

STEPS = [{"title": "Pull out of yard", "expected": "≤ 15 km/h"},
         {"title": "Accelerate to 50 km/h", "expected": "reach 50 km/h"},
         {"title": "Hard brake (ABS)", "expected": "stable stop, no lock-up"},
         {"title": "Return to yard, full stop", "expected": "0 km/h"}]


@pytest.fixture
def truck_run(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    proc = client.post(f"/programs/{pid}/procedures", headers=lead,
                       json={"name": "Yard braking trial", "steps": STEPS})
    assert proc.status_code == 201, proc.text
    return lead, pid, run, proc.json()


def test_post_test_annotation_on_real_drive(client, as_user, org, truck_run, stores):  # noqa: F811
    lead, pid, run, proc = truck_run
    assert client.post(f"/programs/{pid}/procedures", headers=lead,
                       json={"name": "Yard braking trial", "steps": STEPS}).status_code == 409
    ex = client.post(f"/runs/{run['id']}/executions", json={"procedure_id": proc["id"]}, headers=lead).json()
    eid = ex["id"]
    assert ex["status"] == "running" and [s["title"] for s in ex["steps"]] == [s["title"] for s in STEPS]
    assert client.post(f"/executions/{eid}/steps/0/start", json={}, headers=lead).status_code == 422  # recorded: t_s

    # real windows: overspeed ends at 88.13 s, hardest braking at 89.3 s, first full stop at 200.03 s
    marks = [(0, 45, "pass", ""), (45, 88.13, "fail", "overshot to 54.7 km/h"), (88.13, 95, "pass", "ABS active"),
             (95, 200.03, "pass", "")]
    for i, (a, b, res, note) in enumerate(marks):
        assert client.post(f"/executions/{eid}/steps/{i}/start", json={"t_s": a}, headers=lead).status_code == 200
        r = client.post(f"/executions/{eid}/steps/{i}/finish", json={"t_s": b, "result": res, "note": note},
                        headers=lead)
        assert r.status_code == 200, r.text
    assert client.post(f"/executions/{eid}/steps/1/start", json={"t_s": 50}, headers=lead).status_code == 409
    done = client.post(f"/executions/{eid}/finish", json={"status": "done"}, headers=lead).json()
    assert done["status"] == "done"
    assert [(s["t0"], s["t1"], s["result"]) for s in done["steps"]] == [(a, b, r) for a, b, r, _ in marks]

    # the step window holds the real overspeed: data and procedure agree
    d = client.get(f"/runs/{run['id']}", headers=lead).json()
    kmh = next(c for c in d["channels"] if c["name"] == "CCVS1.WheelBasedVehicleSpeed")
    win = client.get(f"/runs/{run['id']}/data", params={"channels": kmh["id"], "t0": 45, "t1": 88.13},
                     headers=lead).json()["channels"][kmh["id"]]
    assert max(win["max"]) == 54.6875
    steps = [e for e in d["events"] if e["level"] == "STEP"]
    assert len(steps) == 8 and steps[3]["text"].endswith("FAIL: Accelerate to 50 km/h (overshot to 54.7 km/h)")
    assert steps[3]["t"] == pytest.approx(88.13, abs=0.001)
    assert client.get(f"/runs/{run['id']}/executions", headers=lead).json()[0]["procedure"] == "Yard braking trial"
    actions = {a["action"] for a in client.get("/audit", headers=as_user(org, "admin", "org_admin")).json()}
    assert {"procedure.create", "procedure.start", "procedure.step_start", "procedure.step_finish",
            "procedure.done"} <= actions


def test_rules_and_access(client, as_user, org, truck_run):
    lead, pid, run, proc = truck_run
    eid = client.post(f"/runs/{run['id']}/executions", json={"procedure_id": proc["id"]}, headers=lead).json()["id"]
    assert client.post(f"/executions/{eid}/steps/0/finish", json={"t_s": 1, "result": "pass"},
                       headers=lead).status_code == 409  # not started
    client.post(f"/executions/{eid}/steps/0/start", json={"t_s": 10}, headers=lead)
    assert client.post(f"/executions/{eid}/steps/0/finish", json={"t_s": 5, "result": "pass"},
                       headers=lead).status_code == 422  # ends before it started
    assert client.post(f"/executions/{eid}/steps/0/finish", json={"t_s": 20},
                       headers=lead).status_code == 422  # result required
    assert client.post(f"/executions/{eid}/steps/9/start", json={"t_s": 1}, headers=lead).status_code == 404
    assert client.post(f"/executions/{eid}/finish", json={"status": "done"}, headers=lead).status_code == 409
    analyst = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert client.get(f"/runs/{run['id']}/executions", headers=analyst).status_code == 200
    assert client.post(f"/executions/{eid}/steps/1/start", json={"t_s": 1}, headers=analyst).status_code == 403
    assert client.post(f"/programs/{pid}/procedures", json={"name": "x", "steps": STEPS},
                       headers=analyst).status_code == 403
    other = as_user(org + "-x", "admin", "org_admin")
    assert client.get(f"/programs/{pid}/procedures", headers=other).status_code == 404
    assert client.post(f"/executions/{eid}/steps/1/start", json={"t_s": 1}, headers=other).status_code == 404
    aborted = client.post(f"/executions/{eid}/finish", json={"status": "aborted"}, headers=lead).json()
    assert aborted["status"] == "aborted"
    assert client.post(f"/executions/{eid}/steps/1/start", json={"t_s": 1}, headers=lead).status_code == 409


def test_live_execution_uses_server_clock(client, as_user, org, truck_run, monkeypatch):
    lead, pid, _, proc = truck_run
    sent = []
    monkeypatch.setattr(live, "publish", lambda rid, m: sent.append(m))
    feed = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "T660 live"}, headers=lead).json()
    from app import parsers
    kmh = {c.name: c for c in parsers.parse(str(REAL / "kenworth_t660_drive.log"), "candump",
                                            str(REAL / "j1939_demo.dbc"))}["CCVS1.WheelBasedVehicleSpeed"]
    now = time.time_ns()  # stream the real samples on today's clock, as a live bridge would
    body = "\n".join(f"ccvs1 wheel_speed={float(v)!r} {now + int(t - kmh.t_ns[0])}" for t, v in
                     zip(kmh.t_ns[:50], kmh.v[:50], strict=True))
    client.post(f"/live/{feed['id']}/write", content=body, headers=lead)
    eid = client.post(f"/runs/{feed['id']}/executions", json={"procedure_id": proc["id"]}, headers=lead).json()["id"]
    before = time.time()
    s = client.post(f"/executions/{eid}/steps/0/start", json={}, headers=lead).json()["steps"][0]
    assert before - 1 <= s["t0_epoch"] <= time.time() + 1  # stamped by the server clock, live time base
    assert any(e["level"] == "STEP" for m in sent for e in m.get("events", []))  # watchers see it instantly
    assert np.isfinite(s["t0"])
