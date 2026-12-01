"""P2 chain end-to-end: requirement → plan → test point + limits → auto checks on ingest (incl. a derived
channel) → closure sign-off → finding → report, on a real J1939 capture (2015 Kenworth T660 yard drive with
hard-braking manoeuvres, Colorado State University). Stores are the in-memory fakes from test_runs."""

import uuid
from pathlib import Path

import pytest
from test_runs import _setup, stores  # noqa: F401  (fixture re-export)

from app import worker

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real"
SPEED, RPM = "CCVS1.WheelBasedVehicleSpeed", "EEC1.EngineSpeed"


@pytest.fixture
def fire(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    req = client.post(f"/programs/{pid}/requirements", headers=lead,
                      json={"code": "REQ-001", "title": "Yard speed shall not exceed 50 km/h"}).json()
    f = client.post(f"/programs/{pid}/formulas", headers=lead,
                    json={"name": "distance", "unit": "m", "expression": f"integral({SPEED}) / 3.6"})
    assert f.status_code == 201, f.text
    assert f.json()["inputs"] == [SPEED]
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "T660 yard trials"}).json()
    tp1 = client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
        "code": "TP-01", "title": "Engine within governed band", "requirement_id": req["id"], "scope": "program",
        "conditions": "Industrial block, dry", "limits": [{"channel": RPM, "kind": "range", "lo": 500, "hi": 2100},
                                                          {"channel": "distance", "kind": "max", "hi": 3000}]})
    assert tp1.status_code == 201, tp1.text
    tp2 = client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
        "code": "TP-02", "title": "Yard speed limit", "limits": [{"channel": SPEED, "kind": "max", "hi": 50}]}).json()
    run = client.post(f"/programs/{pid}/runs", headers=lead, data={"test_points": tp2["id"]}, files={
        "file": ("kenworth_t660_drive.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939_demo.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])  # ingest → derived channels → checks, automatically
    return {"lead": lead, "pid": pid, "plan": plan, "tp1": tp1.json(), "tp2": tp2, "run": run, "req": req}


def test_auto_checks_on_ingest_with_derived_channel(client, fire):
    lead, run = fire["lead"], fire["run"]
    detail = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert detail["status"] == "ready" and not detail["error"], detail["error"]
    dist = next(c for c in detail["channels"] if c["name"] == "distance")
    assert dist["unit"] == "m" and dist["v_max"] == pytest.approx(2556.7, rel=0.005)  # ∫ wheel speed over the drive

    checks = {(c["test_point"], c["limit"]["channel"]): c for c in client.get(f"/runs/{run['id']}/checks",
                                                                               headers=lead).json()}
    assert checks[("TP-01", RPM)]["passed"] is True  # 568.5–1791.25 rpm
    assert checks[("TP-01", "distance")]["passed"] is True
    speed = checks[("TP-02", SPEED)]
    assert speed["passed"] is False and speed["observed"] == 54.6875
    assert speed["t0"] == pytest.approx(65.33, abs=0.05) and speed["t1"] == pytest.approx(88.13, abs=0.05)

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
        "title": "Overspeed in the yard before hard-brake run", "severity": "high", "run_id": run["id"],
        "test_point_id": tp2["id"], "check_result_id": chk["id"], "t0": chk["t0"], "t1": chk["t1"]})
    assert fnd.status_code == 201, fnd.text
    fid = fnd.json()["id"]
    assert client.post(f"/programs/{fire['pid']}/findings", json={"title": "x"}, headers=analyst).status_code == 403
    assert client.post(f"/findings/{fid}/comments", json={"body": "Reached 54.7 km/h before the ABS stop"},
                       headers=analyst).status_code == 201
    got = client.get(f"/findings/{fid}", headers=lead).json()
    assert got["comments"][0]["author"] == "ana" and got["status"] == "open"

    report = client.get(f"/test-plans/{fire['plan']['id']}/report", headers=analyst)
    assert report.status_code == 200 and report.headers["content-type"].startswith("text/html")
    html = report.text
    for needle in ("REQ-001", "TP-01", "CLOSED", "Witnessed by QA", "TP-02", "FAIL", run["sha256"],
                   "Overspeed in the yard before hard-brake run"):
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
                      json={"channel": RPM, "kind": "rate", "hi": 1e6})
    assert lim.status_code == 201 and len(stores.refreshes) > before  # existing runs re-checked
    worker.refresh(stores.refreshes[-1])
    checks = client.get(f"/runs/{fire['run']['id']}/checks", headers=lead).json()
    assert any(c["limit"]["kind"] == "rate" and c["passed"] for c in checks)

    for bad in ("os.system('x')", "1 +", "lambda: 0"):
        r = client.post(f"/programs/{pid}/formulas", json={"name": "bad", "expression": bad}, headers=lead)
        assert r.status_code == 422, bad
    assert client.post(f"/programs/{pid}/formulas", headers=lead,
                       json={"name": "distance", "expression": SPEED}).status_code == 409

    w = client.post(f"/programs/{pid}/workbooks", headers=lead,
                    json={"name": "Yard review", "channels": [SPEED, "distance"]})
    assert w.status_code == 201
    assert client.get(f"/programs/{pid}/workbooks", headers=lead).json()[0]["channels"] == [SPEED, "distance"]
    analyst = as_user(org, "analyst", "analyst")
    client.post(f"/programs/{pid}/members", headers=lead, json={"email": f"analyst@{org}.in", "role": "analyst"})
    mine = client.post(f"/programs/{pid}/workbooks", headers=analyst, json={"name": "Mine", "channels": [SPEED]})
    assert mine.status_code == 201
    assert client.delete(f"/workbooks/{w.json()['id']}", headers=analyst).status_code == 403  # the lead's view
    assert client.delete(f"/workbooks/{mine.json()['id']}", headers=analyst).status_code == 204  # own view
    other = as_user(org + "-z", "admin", "org_admin")
    assert client.get(f"/test-plans/{fire['plan']['id']}", headers=other).status_code == 404
    assert client.get(f"/programs/{pid}/formulas", headers=other).status_code == 404
    assert client.get(f"/test-plans/{fire['plan']['id']}/report", headers=other).status_code == 404


def test_scoped_limits_link_and_window(client, as_user, org, fire):
    """A linked test point judges only runs linked to it, and only inside its evaluation window."""
    lead, run, pid, plan = fire["lead"], fire["run"], fire["pid"], fire["plan"]
    tp3 = client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
        "code": "TP-03", "title": "Engine band while driving",
        "limits": [{"channel": RPM, "kind": "range", "lo": 600, "hi": 2100}]}).json()
    assert tp3["scope"] == "linked"
    url = f"/test-plans/{plan['id']}"
    assert next(p for p in client.get(url, headers=lead).json()["points"]
                if p["code"] == "TP-03")["verdicts"][run["id"]] == "not_linked"

    def verdict_after(fn):
        fn()
        worker.refresh(uuid.UUID(run["id"]))  # what the queued refresh_run job does
        return next(p for p in client.get(url, headers=lead).json()["points"] if p["code"] == "TP-03")

    analyst = as_user(org, "ana2", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana2@{org}.in", "role": "analyst"}, headers=lead)
    assert client.put(f"/test-points/{tp3['id']}/runs/{run['id']}", headers=analyst).status_code == 403
    stranger = as_user(f"other-{org}", "mallory", "org_admin")  # another org's admin: no existence leak
    assert client.put(f"/test-points/{tp3['id']}/runs/{run['id']}", headers=stranger).status_code == 404
    assert client.patch(f"/test-points/{tp3['id']}", json={"scope": "program"}, headers=stranger).status_code == 404
    p = verdict_after(lambda: client.put(f"/test-points/{tp3['id']}/runs/{run['id']}", headers=lead))
    assert p["verdicts"][run["id"]] == "fail" and p["linked_runs"] == [run["id"]]  # idles at 568.5 rpm parked

    win = {"channel": SPEED, "op": ">", "value": 5}
    p = verdict_after(lambda: client.patch(f"/test-points/{tp3['id']}", headers=lead, json={"window": win}))
    assert p["verdicts"][run["id"]] == "pass" and p["window"] == win  # 625–1571 rpm while moving
    chk = next(c for c in client.get(f"/runs/{run['id']}/checks", headers=lead).json() if c["test_point"] == "TP-03")
    assert chk["observed"] == 625.25

    p = verdict_after(lambda: client.delete(f"/test-points/{tp3['id']}/runs/{run['id']}", headers=lead))
    assert p["verdicts"][run["id"]] == "not_linked"
    bad = client.post(f"/programs/{pid}/runs", headers=lead, data={"test_points": str(uuid.uuid4())},
                      files={"file": ("seabird_sta0860.cnv", (REAL / "seabird_sta0860.cnv").read_bytes())})
    assert bad.status_code == 404
    acts = [a["action"] for a in client.get("/audit", headers=as_user(org, "adm", "org_admin")).json()]
    assert {"testpoint.link_run", "testpoint.unlink_run", "testpoint.update"} <= set(acts)
