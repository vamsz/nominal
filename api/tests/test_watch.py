"""AI watch on real recordings: the Kenworth T660 pulling out of the yard (change), cruising (quiet), the bus going
silent when the logger stopped (dropout), PX4 bookkeeping counters (ignored); analyst tool + live agent loop."""

import json

import numpy as np
import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import analyst, live, liveagent, parsers, watch, worker


@pytest.fixture(scope="module")
def truck():
    ch = parsers.parse(str(REAL / "kenworth_t660_drive.log"), "candump", str(REAL / "j1939_demo.dbc"))
    return {c.name: c for c in ch}


def _scan(chans, t_end, base_s=60, recent_s=15):
    series = {n: (c.t_ns, c.v) for n, c in chans.items()}
    meta = {n: (n, c.unit) for n, c in chans.items()}
    return watch.detect(watch.window_stats_np(series, t_end, base_s, recent_s), meta)


def test_detects_real_acceleration_out_of_the_yard(truck):
    t0 = truck["EEC1.EngineSpeed"].t_ns[0]
    (f,) = _scan(truck, t0 + 60 * 10**9)  # last 15 s vs the minute before
    assert f["channel"] == "CCVS1.WheelBasedVehicleSpeed" and f["kind"] == "change"
    assert (f["before"], f["after"]) == (7.8515625, 33.8046875)  # real samples (1/256 km/h resolution)
    assert f["score"] > 8 and f["text"].startswith("CCVS1.WheelBasedVehicleSpeed rose from 7.8")


def test_quiet_while_cruising(truck):
    t0 = truck["EEC1.EngineSpeed"].t_ns[0]
    assert _scan(truck, t0 + 200 * 10**9) == []


def test_real_bus_going_silent_is_a_dropout(truck):
    end = max(c.t_ns[-1] for c in truck.values())
    found = _scan(truck, end + 20 * 10**9)  # logger stopped: samples in the baseline, none in the last 15 s
    assert {f["channel"] for f in found} == {"EEC1.EngineSpeed", "CCVS1.WheelBasedVehicleSpeed"}
    assert all(f["kind"] == "dropout" and "stopped reporting" in f["text"] for f in found)


def test_bookkeeping_counters_ignored_on_real_px4_flight():
    chans = {c.name: c for c in parsers.parse(str(REAL / "px4_v6x_hexa_flight.ulg"), "ulog") if len(c.v)}
    end = max(c.t_ns[-1] for c in chans.values())
    found = _scan(chans, end - 40 * 10**9)  # mid-flight: lots moves, counters always do
    assert found and not any(watch._SKIP.search(f["channel"]) for f in found)
    assert any(f["channel"].startswith(("vehicle_local_position", "vehicle_global_position", "sensor_")) for f in found)


def test_numpy_reference_matches_detector_inputs(truck):
    c = truck["CCVS1.WheelBasedVehicleSpeed"]
    t_end = c.t_ns[0] + 60 * 10**9
    nb, q25, q50, q75, nr, r50 = watch.window_stats_np({"s": (c.t_ns, c.v)}, t_end, 60, 15)["s"]
    base = c.v[(c.t_ns >= t_end - 75 * 10**9) & (c.t_ns < t_end - 15 * 10**9)]
    assert nb == len(base) and q50 == pytest.approx(np.median(base), abs=0.3) and nr > 100


def test_analyst_tool_and_live_agent_watch(client, as_user, org, stores, monkeypatch, truck):  # noqa: F811
    monkeypatch.setattr(live, "publish", lambda *a: None)
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])

    def scripted(messages, tools):
        tool = [m for m in messages if m["role"] == "tool"]
        if not tool:
            return {"content": "", "tool_calls": [{"id": "1", "function": {
                "name": "detect_anomalies", "arguments": json.dumps({"run_id": run["id"], "at_s": 60})}}]}
        res = json.loads(tool[-1]["content"])
        return {"content": " | ".join(f["text"] for f in res["findings"])}

    monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
    monkeypatch.setattr(analyst, "_llm", scripted)
    out = client.post("/analyst/chat", headers=lead, json={
        "run_id": run["id"], "messages": [{"role": "user", "content": "What changed around the one-minute mark?"}]})
    assert out.status_code == 200, out.text
    assert out.json()["reply"].startswith("CCVS1.WheelBasedVehicleSpeed rose from 7.8")
    w = client.get(f"/runs/{run['id']}/watch?at_s=60", headers=lead).json()
    assert [f["channel"] for f in w["findings"]] == ["CCVS1.WheelBasedVehicleSpeed"] and w["t_end_s"] == 60
    assert client.get(f"/runs/{run['id']}/watch", headers=as_user(org + "-x", "admin", "org_admin")).status_code == 404

    # live: stream the first 75 s of the real drive into a feed, then one watch cycle of the live agent
    rpm, kmh = truck["EEC1.EngineSpeed"], truck["CCVS1.WheelBasedVehicleSpeed"]
    feed = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "T660 live"}, headers=lead).json()
    cut = rpm.t_ns[0] + 60 * 10**9
    body = "\n".join(f"{m} v={float(c.v[i])!r} {c.t_ns[i]}" for m, c in (("rpm", rpm), ("kmh", kmh))
                     for i in np.flatnonzero(c.t_ns <= cut))
    assert client.post(f"/live/{feed['id']}/write", content=body, headers=lead).status_code == 200
    liveagent.watch_live([__import__("uuid").UUID(feed["id"])])
    events = client.get(f"/runs/{feed['id']}", headers=lead).json()["events"]
    assert [e["level"] for e in events] == ["WATCH"] and events[0]["text"].startswith("kmh.v rose from 7.8")
    liveagent.watch_live([__import__("uuid").UUID(feed["id"])])  # same finding again within 60 s: not repeated
    assert len(client.get(f"/runs/{feed['id']}", headers=lead).json()["events"]) == 1
