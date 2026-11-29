"""P2 chain end-to-end: requirement → plan → test point + limits → auto checks on ingest (incl. a derived
channel) → closure sign-off → finding → report. Stores are the in-memory fakes from test_runs."""

import pytest
from test_runs import _setup, make_testdata, stores  # noqa: F401  (fixture re-export)

from app import worker


@pytest.fixture
def fire(client, as_user, org, stores, tmp_path):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    req = client.post(f"/programs/{pid}/requirements", headers=lead,
                      json={"code": "REQ-001", "title": "Chamber pressure shall stay below 50 bar"}).json()
    f = client.post(f"/programs/{pid}/formulas", headers=lead,
                    json={"name": "impulse", "unit": "N·s", "expression": "integral(MotorStatus.Thrust)"})
    assert f.status_code == 201, f.text
    assert f.json()["inputs"] == ["MotorStatus.Thrust"]
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "HX-2 qualification"}).json()
    tp1 = client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
        "code": "TP-01", "title": "Nominal burn", "requirement_id": req["id"], "conditions": "Ambient 25 °C",
        "limits": [{"channel": "MotorStatus.ChamberPressure", "kind": "max", "hi": 50},
                   {"channel": "impulse", "kind": "max", "hi": 4000}]})  # cumulative: range would flag t=0
    assert tp1.status_code == 201, tp1.text
    tp2 = client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
        "code": "TP-02", "title": "Nozzle thermal", "limits": [{"channel": "MotorStatus.NozzleTemp", "kind": "max",
                                                                 "hi": 800}]}).json()
    log = tmp_path / "fire.log"
    make_testdata.make_candump(log, 6)
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("fire.log", log.read_bytes()), "dbc": ("m.dbc", make_testdata.DBC.encode())}).json()
    worker.ingest(stores.queued[-1])  # ingest → derived channels → checks, automatically
    return {"lead": lead, "pid": pid, "plan": plan, "tp1": tp1.json(), "tp2": tp2, "run": run, "req": req}


def test_auto_checks_on_ingest_with_derived_channel(client, fire):
    lead, run = fire["lead"], fire["run"]
    detail = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert detail["status"] == "ready" and not detail["error"], detail["error"]
    impulse = next(c for c in detail["channels"] if c["name"] == "impulse")
    assert impulse["unit"] == "N·s" and impulse["v_max"] == pytest.approx(3600, rel=0.02)  # 1200 N × 3 s

    checks = {(c["test_point"], c["limit"]["channel"]): c for c in client.get(f"/runs/{run['id']}/checks",
                                                                               headers=lead).json()}
    assert checks[("TP-01", "MotorStatus.ChamberPressure")]["passed"] is True
    assert checks[("TP-01", "impulse")]["passed"] is True
    nozzle = checks[("TP-02", "MotorStatus.NozzleTemp")]
    assert nozzle["passed"] is False and nozzle["observed"] == pytest.approx(920)
    assert nozzle["t0"] == pytest.approx(1.0, abs=0.02) and nozzle["t1"] == pytest.approx(4.0, abs=0.02)

    plan = client.get(f"/test-plans/{fire['plan']['id']}", headers=lead).json()
    v = {p["code"]: p["verdicts"][run["id"]] for p in plan["points"]}
    assert v == {"TP-01": "pass", "TP-02": "fail"}
    assert plan["summary"] == {"points": 2, "closed": 0, "passing": 1, "failing": 1}
    assert plan["points"][0]["requirement"]["code"] == "REQ-001"


def test_closure_signoff_findings_report(client, as_user, org, fire):
    lead, run, tp1, tp2 = fire["lead"], fire["run"], fire["tp1"], fire["tp2"]
    analyst = as_user(org, "ana", "analyst")
    client.post(f"/programs/{fire['pid']}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)

    body = {"run_id": run["id"], "note": "Witnessed by QA"}
    assert client.post(f"/test-points/{tp2['id']}/close", json=body, headers=lead).status_code == 409  # failing
    assert client.post(f"/test-points/{tp1['id']}/close", json=body, headers=analyst).status_code == 403
    assert client.post(f"/test-points/{tp1['id']}/close", json=body, headers=lead).status_code == 200
    assert client.post(f"/test-points/{tp1['id']}/close", json=body, headers=lead).status_code == 409  # already

    chk = next(c for c in client.get(f"/runs/{run['id']}/checks", headers=lead).json() if c["passed"] is False)
    fnd = client.post(f"/programs/{fire['pid']}/findings", headers=lead, json={
        "title": "Nozzle over-temperature during burn", "severity": "high", "run_id": run["id"],
        "test_point_id": tp2["id"], "check_result_id": chk["id"], "t0": chk["t0"], "t1": chk["t1"]})
    assert fnd.status_code == 201, fnd.text
    fid = fnd.json()["id"]
    assert client.post(f"/programs/{fire['pid']}/findings", json={"title": "x"}, headers=analyst).status_code == 403
    assert client.post(f"/findings/{fid}/comments", json={"body": "Insulation liner thin at aft end"},
                       headers=analyst).status_code == 201
    got = client.get(f"/findings/{fid}", headers=lead).json()
    assert got["comments"][0]["author"] == "ana" and got["status"] == "open"

    report = client.get(f"/test-plans/{fire['plan']['id']}/report", headers=analyst)
    assert report.status_code == 200 and report.headers["content-type"].startswith("text/html")
    html = report.text
    for needle in ("REQ-001", "TP-01", "CLOSED", "Witnessed by QA", "TP-02", "FAIL", run["sha256"],
                   "Nozzle over-temperature during burn"):
        assert needle in html, needle

    assert client.post(f"/findings/{fid}/resolve", headers=lead).json()["status"] == "resolved"
    assert client.post(f"/test-points/{tp1['id']}/reopen", headers=lead).json()["status"] == "open"
    actions = {a["action"] for a in client.get("/audit", headers=as_user(org, "admin", "org_admin")).json()}
    assert {"testpoint.close", "testpoint.reopen", "finding.create", "finding.comment", "finding.resolve",
            "report.generate", "run.checked", "formula.create", "requirement.create"} <= actions


def test_limits_formulas_workbooks_validation_and_refresh(client, as_user, org, fire, stores):  # noqa: F811
    lead, pid = fire["lead"], fire["pid"]
    tp = fire["tp1"]["id"]
    assert client.post(f"/test-points/{tp}/limits", headers=lead,
                       json={"channel": "x", "kind": "range", "lo": 5, "hi": 1}).status_code == 422
    assert client.post(f"/test-points/{tp}/limits", headers=lead,
                       json={"channel": "x", "kind": "duration", "hi": 1}).status_code == 422
    before = len(stores.refreshes)
    lim = client.post(f"/test-points/{tp}/limits", headers=lead,
                      json={"channel": "MotorStatus.Thrust", "kind": "rate", "hi": 1e6})
    assert lim.status_code == 201 and len(stores.refreshes) > before  # existing runs re-checked
    worker.refresh(stores.refreshes[-1])
    checks = client.get(f"/runs/{fire['run']['id']}/checks", headers=lead).json()
    assert any(c["limit"]["kind"] == "rate" and c["passed"] for c in checks)

    for bad in ("os.system('x')", "1 +", "lambda: 0"):
        r = client.post(f"/programs/{pid}/formulas", json={"name": "bad", "expression": bad}, headers=lead)
        assert r.status_code == 422, bad
    assert client.post(f"/programs/{pid}/formulas", headers=lead,
                       json={"name": "impulse", "expression": "MotorStatus.Thrust"}).status_code == 409

    w = client.post(f"/programs/{pid}/workbooks", headers=lead,
                    json={"name": "Burn review", "channels": ["MotorStatus.Thrust", "impulse"]})
    assert w.status_code == 201
    assert client.get(f"/programs/{pid}/workbooks", headers=lead).json()[0]["channels"] == ["MotorStatus.Thrust",
                                                                                           "impulse"]
    other = as_user(org + "-z", "admin", "org_admin")
    assert client.get(f"/test-plans/{fire['plan']['id']}", headers=other).status_code == 404
    assert client.get(f"/programs/{pid}/formulas", headers=other).status_code == 404
    assert client.get(f"/test-plans/{fire['plan']['id']}/report", headers=other).status_code == 404
