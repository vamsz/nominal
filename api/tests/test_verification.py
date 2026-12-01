"""Requirement Verification Matrix / GSQR tracker on the real Kenworth T660 yard drive: an essential requirement
verified (closed on real evidence), one failing (real overspeed), a desirable one not covered; CSV + report."""

from test_runs import REAL, _setup, stores  # noqa: F401

from app import worker


def test_gsqr_matrix_on_real_truck_evidence(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    req = {}
    for code, title, cat, ref, target in (
            ("QR-01", "Engine operates within governed speed", "essential", "GSQR 101 para 4.1", "<= 2100 rpm"),
            ("QR-02", "Yard speed limit respected", "essential", "GSQR 101 para 4.2", "<= 50 km/h"),
            ("QR-03", "Cab noise below limit", "desirable", "GSQR 101 para 6.3", "<= 80 dBA")):
        r = client.post(f"/programs/{pid}/requirements", headers=lead, json={
            "code": code, "title": title, "category": cat, "reference": ref, "target": target})
        assert r.status_code == 201 and r.json()["category"] == cat
        req[code] = r.json()["id"]
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Yard trials"}).json()
    tp = {}
    for code, rq, ch, hi in (("TP-RPM", "QR-01", "EEC1.EngineSpeed", 2100),
                             ("TP-SPD", "QR-02", "CCVS1.WheelBasedVehicleSpeed", 50)):
        tp[code] = client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={"scope": "program", 
            "code": code, "title": code, "requirement_id": req[rq],
            "limits": [{"channel": ch, "kind": "max", "hi": hi}]}).json()
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    client.post(f"/test-points/{tp['TP-RPM']['id']}/close", headers=lead,
                json={"run_id": run["id"], "note": "peak 1791 rpm"})

    m = client.get(f"/programs/{pid}/verification", headers=lead).json()
    status = {r["code"]: r["status"] for r in m["rows"]}
    assert status == {"QR-01": "verified", "QR-02": "failed", "QR-03": "not_covered"}
    assert m["summary"]["essential"] == {"total": 2, "verified": 1, "failed": 1, "in_progress": 0, "not_covered": 0}
    qr1 = next(r for r in m["rows"] if r["code"] == "QR-01")
    ev = qr1["test_points"][0]["evidence"]
    assert ev["sha256"] == run["sha256"] and qr1["test_points"][0]["closed_by"].startswith("lead@")
    assert [r["code"] for r in m["rows"]][:2] == ["QR-02", "QR-01"]  # essential failures first

    csv = client.get(f"/programs/{pid}/verification.csv", headers=lead)
    assert csv.status_code == 200 and run["sha256"] in csv.text and "not_covered" in csv.text
    rep = client.get(f"/programs/{pid}/verification/report", headers=lead).text
    assert "VERIFIED" in rep and "FAILED" in rep and run["sha256"] in rep and "GSQR 101 para 4.2" in rep
    outsider = as_user(org + "-x", "admin", "org_admin")
    assert client.get(f"/programs/{pid}/verification", headers=outsider).status_code == 404
