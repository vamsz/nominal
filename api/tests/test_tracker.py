"""Program Tracker on the real Kenworth T660 yard drive: test points planned / flown / closed and requirement coverage
computed from real check results, a milestone gated on the test plan, a risk on the 5 × 5 matrix."""

from datetime import date, timedelta

from test_runs import REAL, _setup, stores  # noqa: F401

from app import worker


def test_tracker_progress_from_real_runs(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    rq = client.post(
        f"/programs/{pid}/requirements",
        headers=lead,
        json={"code": "QR-01", "title": "Governed engine speed", "target": "<= 2100 rpm"},
    ).json()
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Yard trials"}).json()
    tps = [
        client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={"scope": "program", **b}).json()
        for b in (
            {
                "code": "TP-RPM",
                "title": "Engine speed",
                "requirement_id": rq["id"],
                "limits": [{"channel": "EEC1.EngineSpeed", "kind": "max", "hi": 2100}],
            },
            {
                "code": "TP-SPD",
                "title": "Yard speed",
                "limits": [{"channel": "CCVS1.WheelBasedVehicleSpeed", "kind": "max", "hi": 50}],
            },
            {"code": "TP-COLD", "title": "Cold start (not yet flown)"},
        )
    ]
    gate = client.post(
        f"/programs/{pid}/milestones",
        headers=lead,
        json={
            "name": "Yard trials complete",
            "due": (date.today() + timedelta(days=30)).isoformat(),
            "plan_id": plan["id"],
        },
    )
    late = client.post(
        f"/programs/{pid}/milestones",
        headers=lead,
        json={"name": "CDR", "due": (date.today() - timedelta(days=3)).isoformat()},
    ).json()
    assert gate.status_code == 201 and late["status"] == "overdue"

    t = client.get(f"/programs/{pid}/tracker", headers=lead).json()
    assert t["progress"]["points"] == {"planned": 3, "flown": 0, "closed": 0}

    run = client.post(
        f"/programs/{pid}/runs",
        headers=lead,
        files={
            "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
            "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes()),
        },
    ).json()
    worker.ingest(stores.queued[-1])
    client.post(f"/test-points/{tps[0]['id']}/close", headers=lead, json={"run_id": run["id"], "note": "1791 rpm peak"})

    t = client.get(f"/programs/{pid}/tracker", headers=lead).json()
    p = t["progress"]
    assert p["points"] == {"planned": 3, "flown": 2, "closed": 1}  # the real drive checked 2 points, 1 signed off
    assert p["requirements"]["verified"] == 1 and p["runs"]["total"] == 1 and p["runs"]["weekly"][-1]["runs"] == 1
    ms = {m["name"]: m for m in t["milestones"]}
    assert ms["Yard trials complete"]["status"] == "planned" and ms["Yard trials complete"]["plan"]["closed"] == 1
    assert ms["CDR"]["status"] == "overdue"
    assert client.patch(f"/milestones/{late['id']}", headers=lead, json={"done": True}).json()["status"] == "done"

    risk = client.post(
        f"/programs/{pid}/risks",
        headers=lead,
        json={
            "title": "Overspeed in yard (TP-SPD fails on the real drive)",
            "likelihood": 4,
            "impact": 4,
            "mitigation": "Governor setting review",
            "owner": "lead",
        },
    ).json()
    assert risk["score"] == 16 and risk["level"] == "high"
    assert (
        client.patch(f"/risks/{risk['id']}", headers=lead, json={"status": "mitigating", "likelihood": 2}).json()[
            "level"
        ]
        == "medium"
    )
    assert (
        client.post(
            f"/programs/{pid}/risks", headers=lead, json={"title": "x", "likelihood": 6, "impact": 1}
        ).status_code
        == 422
    )
    eng = as_user(org, "eng", "test_engineer")
    client.post(f"/programs/{pid}/members", json={"email": f"eng@{org}.in", "role": "test_engineer"}, headers=lead)
    assert client.get(f"/programs/{pid}/tracker", headers=eng).status_code == 200  # members read
    assert (
        client.post(
            f"/programs/{pid}/risks", headers=eng, json={"title": "y", "likelihood": 1, "impact": 1}
        ).status_code
        == 403
    )  # leads edit
    outsider = as_user(org + "-x", "admin", "org_admin")
    assert client.get(f"/programs/{pid}/tracker", headers=outsider).status_code == 404
