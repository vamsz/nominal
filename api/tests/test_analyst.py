"""Analyst loop with a scripted model (the real local LLM is exercised in deploy/smoke.py)."""

import json

import numpy as np
import pytest
from test_runs import _setup, make_testdata, stores  # noqa: F401

from app import analyst, worker


def test_psd_finds_dominant_frequency():
    ts = np.arange(0, 20, 0.01)
    v = 3 * np.sin(2 * np.pi * 5 * ts) + 0.5 * np.sin(2 * np.pi * 17 * ts)
    out = analyst.psd(ts, v)
    assert out["sample_rate_hz"] == pytest.approx(100)
    assert [round(p["hz"]) for p in out["peaks_hz"][:2]] == [5, 17]


def test_offline_without_model(client, as_user, org, monkeypatch):
    monkeypatch.setattr(analyst, "LLM_URL", "")
    h = as_user(org, "lead", "program_lead")
    assert client.get("/analyst/status", headers=h).json()["online"] is False
    assert client.post("/analyst/chat", json={"messages": [{"role": "user", "content": "hi"}]},
                       headers=h).status_code == 503


def test_tool_loop_runs_as_user(client, as_user, org, stores, tmp_path, monkeypatch):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    p = tmp_path / "f.ulg"
    make_testdata.make_ulog(p, 20)
    run = client.post(f"/programs/{pid}/runs", files={"file": ("sortie.ulg", p.read_bytes())}, headers=lead).json()
    worker.ingest(stores.queued[-1])

    seen = []

    def scripted(messages, tools):
        seen.append(messages)
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "function": {
                "name": "channel_stats",
                "arguments": json.dumps({"run_id": run["id"], "channel": "vehicle_local_position.z"})}}]}
        stats = json.loads(tool_msgs[-1]["content"])
        if "error" in stats:
            return {"content": "I can't access that run."}
        return {"content": f"Max altitude: {-stats['min']:.1f} m at t={stats['t_min_s']} s in {stats['run']}."}

    monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
    monkeypatch.setattr(analyst, "_llm", scripted)
    r = client.post("/analyst/chat", headers=lead, json={
        "run_id": run["id"], "messages": [{"role": "user", "content": "How high did it fly?"}]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["reply"] == "Max altitude: 40.0 m at t=19.99 s in sortie."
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
    assert any(a["action"] == "analyst.query" and a["detail"]["question"] == "How high did it fly?" for a in audit)


def test_text_tool_calls_and_string_numbers_are_accepted():
    calls = analyst._calls_in_text('Sure. {"name": "compute_psd", "parameters": {"run_id": "x", "t0": "0"}}')
    assert calls[0]["function"]["name"] == "compute_psd"
    assert json.loads(calls[0]["function"]["arguments"])["t0"] == "0"
    assert analyst._calls_in_text('{"name": "rm_rf", "parameters": {}}') == []  # unknown tools ignored
    assert analyst._calls_in_text("Max altitude was 40 m.") == []
    assert analyst._num("0") == 0.0 and analyst._num("") is None and analyst._num(2) == 2.0
    assert analyst._num("null") is None and analyst._num("None") is None
