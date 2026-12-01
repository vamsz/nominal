"""Analyst loop with a scripted model (the real local LLM is exercised in deploy/smoke.py)."""

import json

import numpy as np
import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import analyst, worker


def test_psd_on_real_imu_matches_periodogram():
    """Real bench log: the vehicle was rocked by hand at ~1 Hz. Welch PSD (ours) vs a plain FFT periodogram."""
    from app import parsers

    ch = {c.name: c for c in parsers.parse(str(REAL / "sample.ulg"), "ulog")}
    for name in ("sensor_combined.gyro_rad[0]", "vehicle_attitude.roll_deg"):  # same motion, two sensors
        c = ch[name]
        ts = (c.t_ns - c.t_ns[0]) / 1e9
        out = analyst.psd(ts, c.v)
        fs = out["sample_rate_hz"]
        tu = np.arange(ts[0], ts[-1], 1 / fs)
        x = np.interp(tu, ts, c.v)
        spec = np.abs(np.fft.rfft(x - x.mean())) ** 2
        f_ref = np.fft.rfftfreq(len(x), 1 / fs)[1:][spec[1:].argmax()]
        assert abs(out["peaks_hz"][0]["hz"] - f_ref) <= out["resolution_hz"], name
        assert out["peaks_hz"][0]["hz"] == pytest.approx(0.977, abs=0.01)
    assert analyst.psd(ts, c.v)["sample_rate_hz"] == pytest.approx(83.3, abs=0.1)  # PX4 attitude rate in this log


def test_offline_without_model(client, as_user, org, monkeypatch):
    monkeypatch.setattr(analyst, "LLM_URL", "")
    h = as_user(org, "lead", "program_lead")
    assert client.get("/analyst/status", headers=h).json()["online"] is False
    assert client.post("/analyst/chat", json={"messages": [{"role": "user", "content": "hi"}]},
                       headers=h).status_code == 503


def test_tool_loop_runs_as_user(client, as_user, org, stores, monkeypatch):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    real = (REAL / "sample.ulg").read_bytes()  # genuine PX4 log
    run = client.post(f"/programs/{pid}/runs", files={"file": ("sortie.ulg", real)}, headers=lead).json()
    worker.ingest(stores.queued[-1])

    seen = []

    def scripted(messages, tools):
        seen.append(messages)
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "function": {
                "name": "channel_stats",
                "arguments": json.dumps({"run_id": run["id"], "channel": "sensor_combined.accelerometer_m_s2[2]"})}}]}
        stats = json.loads(tool_msgs[-1]["content"])
        if "error" in stats:
            return {"content": "I can't access that run."}
        return {"content": f"Peak vertical accel: {stats['min']:.2f} m/s² at t={stats['t_min_s']:.2f} s "
                           f"in {stats['run']}."}

    monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
    monkeypatch.setattr(analyst, "_llm", scripted)
    r = client.post("/analyst/chat", headers=lead, json={
        "run_id": run["id"], "messages": [{"role": "user", "content": "What was the peak vertical acceleration?"}]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["reply"].startswith("Peak vertical accel: -14.11 m/s² at t=")  # real IMU, from the tool, not the model
    assert out["trace"][0]["tool"] == "channel_stats" and out["trace"][0]["ok"]
    assert out["run_ids"] == [run["id"]]
    assert run["id"] in seen[0][0]["content"]  # run context passed to the model

    # same question from another org: the tool runs as that user and cannot see the run
    other = as_user(org + "-o", "admin", "org_admin")
    out2 = client.post("/analyst/chat", headers=other, json={
        "messages": [{"role": "user", "content": "How high did it fly?"}]})
    assert out2.status_code == 200
    assert out2.json()["trace"][0]["ok"] is False and "not found" in out2.json()["trace"][0]["preview"]

    audit = client.get("/audit", headers=as_user(org, "admin", "org_admin")).json()
    q = "What was the peak vertical acceleration?"
    assert any(a["action"] == "analyst.query" and a["detail"]["question"] == q for a in audit)


def test_text_tool_calls_and_string_numbers_are_accepted():
    calls = analyst._calls_in_text('Sure. {"name": "compute_psd", "parameters": {"run_id": "x", "t0": "0"}}')
    assert calls[0]["function"]["name"] == "compute_psd"
    assert json.loads(calls[0]["function"]["arguments"])["t0"] == "0"
    assert analyst._calls_in_text('{"name": "rm_rf", "parameters": {}}') == []  # unknown tools ignored
    assert analyst._calls_in_text("Max altitude was 40 m.") == []
    assert analyst._num("0") == 0.0 and analyst._num("") is None and analyst._num(2) == 2.0
    assert analyst._num("null") is None and analyst._num("None") is None


def test_runs_with_failed_checks_tool_on_real_truck(client, as_user, org, stores, monkeypatch):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Yard"}).json()
    client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={"scope": "program", 
        "code": "TP-SPD", "title": "Yard speed", "limits": [{"channel": "CCVS1.WheelBasedVehicleSpeed", "kind": "max",
                                                           "hi": 50}]})
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])

    def scripted(messages, tools):
        tool = [m for m in messages if m["role"] == "tool"]
        if not tool:
            return {"content": "", "tool_calls": [{"id": "1", "function": {"name": "runs_with_failed_checks",
                                                                           "arguments": "{}"}}]}
        r = json.loads(tool[-1]["content"])[0]
        f = r["failures"][0]
        return {"content": f"{r['run']}: {f['test_point']} failed ({f['detail']})"}

    monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
    monkeypatch.setattr(analyst, "_llm", scripted)
    q = {"messages": [{"role": "user", "content": "Which runs failed?"}]}
    out = client.post("/analyst/chat", headers=lead, json=q)
    assert out.json()["reply"].startswith("truck: TP-SPD failed")
    assert run["id"] in out.json()["run_ids"]


def test_ned_altitude_note_on_real_log(client, as_user, org, stores, monkeypatch):  # noqa: F811
    """PX4 z is metres DOWN: the tool states the highest point as -min(z) so a small model cannot flip the sign."""
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", files={"file": ("sortie.ulg", (REAL / "sample.ulg").read_bytes())},
                      headers=lead).json()
    worker.ingest(stores.queued[-1])
    got = {}

    def scripted(messages, tools):
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if not tool_msgs:
            args = json.dumps({"run_id": run["id"], "channel": "vehicle_local_position.z"})
            call = {"id": "1", "function": {"name": "channel_stats", "arguments": args}}
            return {"content": "", "tool_calls": [call]}
        got.update(json.loads(tool_msgs[-1]["content"]))
        return {"content": "done"}

    monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
    monkeypatch.setattr(analyst, "_llm", scripted)
    assert client.post("/analyst/chat", headers=lead, json={"run_id": run["id"], "messages": [
        {"role": "user", "content": "max altitude?"}]}).status_code == 200
    assert got["altitude_note"].startswith(f"NED frame, z is DOWN. Highest point = {-got['min']:.2f} m")
