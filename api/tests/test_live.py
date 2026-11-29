"""Live Ops: line protocol/JSON push → live run → redline alerts → stop → ordinary run. Stores faked (see test_runs)."""

import uuid

import numpy as np
import pytest
from test_runs import stores  # noqa: F401  (fixture)

from app import connections, live, liveagent
from app.models import Channel
from app.parsers import _euler_deg


@pytest.fixture
def published(monkeypatch):
    msgs = []
    monkeypatch.setattr(live, "publish", lambda rid, m: msgs.append((rid, m)))
    monkeypatch.setattr(live, "agent_online", lambda: True)
    return msgs


def _program(client, as_user, org):
    lead = as_user(org, "lead", "program_lead")
    pid = client.post("/programs", json={"name": "Range"}, headers=lead).json()["id"]
    return lead, pid


def test_line_protocol():
    pts = live.parse_line_protocol(
        'thrust_stand,stand=B,motor=HX\\ 2 thrust_n=1203.5,armed=t,chamber=41i,note="ok go" 1700000000000000000\n'
        "# comment\n\ncpu usage_idle=97.5", now_ns=5)
    assert pts["thrust_stand.HX 2.B.thrust_n"] == ([1700000000000000000], [1203.5])  # tags sorted by key
    assert pts["thrust_stand.HX 2.B.armed"][1] == [1.0]
    assert pts["thrust_stand.HX 2.B.chamber"][1] == [41.0]
    assert "thrust_stand.HX 2.B.note" not in pts  # strings aren't samples
    assert pts["cpu.usage_idle"] == ([5], [97.5])  # no timestamp → arrival time
    with pytest.raises(ValueError):
        live.parse_line_protocol("just_a_measurement", 0)


def test_json_points():
    pts = live.parse_json_points([{"t_ns": 10, "values": {"a": 1, "b": True, "c": "x"}}, {"values": {"a": 2}}], 99)
    assert pts == {"a": ([10, 99], [1.0, 2.0])}
    with pytest.raises(ValueError):
        live.parse_json_points({"a": 1}, 0)


def test_push_feed_end_to_end(client, as_user, org, stores, published):  # noqa: F811
    lead, pid = _program(client, as_user, org)
    feed = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "Thrust stand B"}, headers=lead)
    assert feed.status_code == 201 and feed.json()["status"] == "live"
    rid = feed.json()["id"]

    lines = "\n".join(f"stand thrust_n={100 + i},pc_bar={30 + i / 10} {1_700_000_000_000_000_000 + i * 10_000_000}"
                      for i in range(50))
    r = client.post(f"/live/{rid}/write", content=lines, headers={**lead, "content-type": "text/plain"})
    assert r.status_code == 200 and r.json() == {"accepted": 100, "channels": 2}
    r = client.post(f"/live/{rid}/write", json={"t_ns": 1_700_000_001_000_000_000, "values": {"stand.thrust_n": 500}},
                    headers=lead)
    assert r.json()["accepted"] == 1

    run = client.get(f"/runs/{rid}", headers=lead).json()
    th = next(c for c in run["channels"] if c["name"] == "stand.thrust_n")
    assert (th["sample_count"], th["v_min"], th["v_max"]) == (51, 100, 500)  # stats merged across batches
    assert run["sample_count"] == 101 and run["duration_s"] == pytest.approx(1.0)
    assert published[0][0] == uuid.UUID(rid) and len(published[0][1]["ch"]) == 2  # watchers got the batch
    assert client.get(f"/runs/{rid}/data?channels={th['id']}", headers=lead).status_code == 200  # plottable while live

    dash = client.get("/live", headers=lead).json()
    assert dash["agent_online"] and [f["id"] for f in dash["feeds"]] == [rid]
    assert dash["feeds"][0]["channels"] == 2 and dash["feeds"][0]["program"] == "Range"

    assert client.post(f"/runs/{rid}/reparse", headers=lead).status_code == 409  # no raw file behind a live run
    stop = client.post(f"/live/{rid}/stop", headers=lead)
    assert stop.json()["status"] == "ready" and stores.refreshes == [uuid.UUID(rid)]  # checks/formulas run next
    assert client.post(f"/live/{rid}/write", content="stand thrust_n=1", headers=lead).status_code == 409
    actions = [a["action"] for a in client.get("/audit", headers=as_user(org, "admin", "org_admin")).json()]
    assert "live.start" in actions and "live.stop" in actions


def test_live_redline_alerts_and_webhook(client, as_user, org, stores, published, monkeypatch):  # noqa: F811
    monkeypatch.setattr(connections, "check_url", lambda u: u)  # no DNS in unit tests
    lead, pid = _program(client, as_user, org)
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Static fire"}).json()
    client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
        "code": "TP-PC", "title": "Chamber pressure redline",
        "limits": [{"channel": "motor.pc_bar", "kind": "max", "hi": 60}]})
    hook = client.post(f"/programs/{pid}/webhooks", headers=lead,
                       json={"name": "range-slack", "url": "https://hooks.example.com/x", "events": ["live.redline"]})
    assert hook.status_code == 201, hook.text
    sent = []
    monkeypatch.setattr(connections, "enqueue_deliveries", lambda ids: sent.extend(ids))
    rid = client.post(f"/programs/{pid}/live", json={"kind": "push"}, headers=lead).json()["id"]

    client.post(f"/live/{rid}/write", content="motor pc_bar=55\nmotor pc_bar=58", headers=lead)
    assert not published[-1][1]["alerts"]
    client.post(f"/live/{rid}/write", content="motor pc_bar=61.5\nmotor pc_bar=63", headers=lead)
    alert = published[-1][1]["alerts"][0]
    assert alert["test_point"] == "TP-PC" and alert["observed"] == 63 and len(sent) == 1
    client.post(f"/live/{rid}/write", content="motor pc_bar=70", headers=lead)
    assert not published[-1][1]["alerts"]  # throttled: one alert per limit per 10 s
    run = client.get(f"/runs/{rid}", headers=lead).json()
    assert [e["level"] for e in run["events"]] == ["REDLINE"]
    assert client.get("/live", headers=lead).json()["feeds"][0]["alerts"] == 1


def test_live_start_rules(client, as_user, org, monkeypatch):
    lead, pid = _program(client, as_user, org)
    analyst = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", headers=lead, json={"email": f"ana@{org}.in", "role": "analyst"})
    assert client.post(f"/programs/{pid}/live", json={"kind": "push"}, headers=analyst).status_code in (403, 404)
    bad = client.post(f"/programs/{pid}/live", json={"kind": "mavlink_udp", "port": 80}, headers=lead)
    assert bad.status_code == 422
    port = 14550 + int(uuid.uuid4().int % 10)
    ok = client.post(f"/programs/{pid}/live", json={"kind": "mavlink_udp", "port": port}, headers=lead)
    if ok.status_code == 201:  # another test may hold the port in the shared test DB
        assert client.post(f"/programs/{pid}/live", json={"kind": "mavlink_udp", "port": port},
                           headers=lead).status_code == 409
        client.post(f"/live/{ok.json()['id']}/stop", headers=lead)
    assert client.post(f"/programs/{pid}/live", json={"kind": "opensky", "bbox": [0, 0, 10, 10]},
                       headers=lead).status_code == 422  # 100 sq deg: too big
    monkeypatch.setattr(connections, "INTERNET", False)
    assert client.post(f"/programs/{pid}/live", json={"kind": "opensky", "bbox": [12, 77, 13, 78]},
                       headers=lead).status_code == 403
    assert client.post(f"/programs/{pid}/live", json={"kind": "replay"}, headers=lead).status_code == 422


def test_replay_prefers_flight_review_topics():
    def ch(name, lo=0.0, hi=1.0):
        return Channel(name=name, unit="", sample_count=10, v_min=lo, v_max=hi)
    picked = liveagent.replay_channels([ch("zz.x"), ch("vehicle_attitude.roll_deg"),
                                        ch("battery_status.voltage_v", 1, 1),
                                        ch("vehicle_local_position_1.z"), Channel(name="a", sample_count=0)])
    assert [c.name for c in picked] == ["vehicle_attitude.roll_deg", "vehicle_local_position_1.z",
                                        "battery_status.voltage_v", "zz.x"]


def test_decimate_keeps_spikes():
    t = np.arange(10_000, dtype=np.int64) * 1_000_000
    v = np.zeros(10_000)
    v[4321] = 99.0
    d = live._decimate(t, v)
    assert len(d["t"]) <= 200 and max(d["v"]) == 99.0


def test_euler_from_quaternion():
    half = np.radians(30) / 2  # 30° roll
    r, p, y = _euler_deg(np.array([[1.0, 0, 0, 0], [np.cos(half), np.sin(half), 0, 0]]))
    assert np.allclose(r, [0, 30]) and np.allclose(p, 0) and np.allclose(y, 0)
