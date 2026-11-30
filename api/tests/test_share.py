"""Share Portal on a real flight log (PX4 hexa, Pixhawk 6X): a vendor program lead shares two channels and a time
window with a government lab; the lab sees only that, every access lands in the vendor's audit log, exports are
watermarked, and revoke / expiry cut access off."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import worker
from app.db import SessionLocal
from app.models import Share

ALT, ROLL, Z = "vehicle_local_position.z", "vehicle_attitude.roll_deg", "vehicle_local_position.vz"


@pytest.fixture
def shared(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(
        f"/programs/{pid}/runs",
        files={"file": ("hexa.ulg", (REAL / "px4_v6x_hexa_flight.ulg").read_bytes())},
        headers=lead,
    ).json()
    worker.ingest(stores.queued[-1])
    govt_org = f"govt-{uuid.uuid4().hex[:6]}"
    govt = as_user(govt_org, "officer", "external_viewer")
    s = client.post(
        f"/runs/{run['id']}/shares",
        json={
            "grantee_org": govt_org,
            "channels": [ALT, ROLL],
            "t0_s": 300,
            "t1_s": 400,
            "expires_in_days": 7,
            "note": "TP-1 evidence for DGQA",
        },
        headers=lead,
    )
    assert s.status_code == 201, s.text
    return {"lead": lead, "pid": pid, "run": run, "govt": govt, "govt_org": govt_org, "share": s.json()}


def test_grantee_sees_only_the_grant(client, shared):
    g, sid = shared["govt"], shared["share"]["id"]
    assert client.get(f"/runs/{shared['run']['id']}", headers=g).status_code == 404  # no way into the program
    lst = client.get("/shared", headers=g).json()
    assert [x["id"] for x in lst] == [sid] and lst[0]["owner_org"]
    v = client.get(f"/shared/{sid}", headers=g).json()
    assert {c["name"] for c in v["channels"]} == {ALT, ROLL} and v["run"]["window"] == [300, 400]
    assert v["watermark"].startswith("Shared to officer@") and sid[:8] in v["watermark"]
    ids = {c["name"]: c["id"] for c in v["channels"]}
    d = client.get(f"/shared/{sid}/data?channels={ids[ALT]}&t0=0&t1=999", headers=g).json()
    ts = d["channels"][ids[ALT]]["t"]
    assert d["t0"] == 300 and d["t1"] == 400 and ts and 300 <= min(ts) and max(ts) <= 400  # clamped to the window

    owner = client.get(f"/runs/{shared['run']['id']}", headers=shared["lead"]).json()
    other = next(c["id"] for c in owner["channels"] if c["name"] == Z)
    assert client.get(f"/shared/{sid}/data?channels={other}", headers=g).status_code == 403  # not in the grant

    csv_text = client.get(f"/shared/{sid}/export.csv?channels={ids[ROLL]}", headers=g).text
    lines = csv_text.splitlines()
    assert lines[0].startswith("# CONTROLLED DATA · Shared to officer@") and sid[:8] in lines[0]
    assert lines[2] == "t_s,channel,unit,value"
    t = [float(x.split(",")[0]) for x in lines[3:]]
    assert len(t) > 100 and 300 <= min(t) and max(t) <= 400 and all(x.split(",")[1] == ROLL for x in lines[3:])


def test_every_access_is_audited_for_the_owner(client, shared):
    g, sid = shared["govt"], shared["share"]["id"]
    client.get(f"/shared/{sid}", headers=g)
    client.get(
        f"/shared/{sid}/export.csv?channels={client.get(f'/shared/{sid}', headers=g).json()['channels'][0]['id']}",
        headers=g,
    )
    log = client.get(f"/shares/{sid}/access", headers=shared["lead"]).json()
    assert [a["action"] for a in log][:3] == ["share.export", "share.view", "share.view"]
    uses = [a for a in log if a["action"] != "share.create"]
    assert len(uses) == 3 and all(
        a["who"].startswith("officer@") and a["detail"]["grantee_org"] == shared["govt_org"] for a in uses
    )
    lst = client.get(f"/programs/{shared['pid']}/shares", headers=shared["lead"]).json()
    assert lst[0]["access_count"] == 3 and lst[0]["status"] == "active"
    assert client.get(f"/shares/{sid}/access", headers=g).status_code == 404  # grantees don't read the owner's log


def test_revoke_and_expiry_cut_access(client, shared):
    g, sid = shared["govt"], shared["share"]["id"]
    assert client.post(f"/shares/{sid}/revoke", headers=shared["lead"]).json()["status"] == "revoked"
    assert client.get(f"/shared/{sid}", headers=g).status_code == 410
    assert client.get("/shared", headers=g).json() == []

    s2 = client.post(
        f"/runs/{shared['run']['id']}/shares",
        json={"grantee_org": shared["govt_org"], "channels": [ALT]},
        headers=shared["lead"],
    ).json()
    with SessionLocal() as db:  # the clock moves on
        db.get(Share, uuid.UUID(s2["id"])).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert client.get(f"/shared/{s2['id']}", headers=g).status_code == 410


def test_only_leads_share_and_grants_are_validated(client, as_user, org, shared):
    rid = shared["run"]["id"]
    eng = as_user(org, "eng", "test_engineer")
    client.post(
        f"/programs/{shared['pid']}/members",
        json={"email": f"eng@{org}.in", "role": "test_engineer"},
        headers=shared["lead"],
    )
    body = {"grantee_email": "dgqa@lab.gov.in", "channels": [ALT]}
    assert client.post(f"/runs/{rid}/shares", json=body, headers=eng).status_code == 403
    assert (
        client.post(
            f"/runs/{rid}/shares", json={**body, "channels": ["no.such.channel"]}, headers=shared["lead"]
        ).status_code
        == 422
    )
    assert (
        client.post(f"/runs/{rid}/shares", json={**body, "grantee_org": "x"}, headers=shared["lead"]).status_code == 422
    )
    ok = client.post(f"/runs/{rid}/shares", json=body, headers=shared["lead"])
    assert ok.status_code == 201 and ok.json()["grantee_email"] == "dgqa@lab.gov.in"
    stranger = as_user(f"other-{uuid.uuid4().hex[:6]}", "x", "program_lead")
    assert client.get(f"/shared/{ok.json()['id']}", headers=stranger).status_code == 404
