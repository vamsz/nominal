"""Ask AI investigations on real logs: what changed, similar past cases with what engineers recorded, one bundle."""
import json
import uuid

from test_config import _ingest
from test_runs import _setup, stores  # noqa: F401

from app import analyst


def _ask(client, lead, monkeypatch, tool, run_id):
    """Scripted model: calls one tool, returns its raw result as the reply."""
    def scripted(messages, tools):
        done = [m for m in messages if m["role"] == "tool"]
        if not done:
            return {"content": "", "tool_calls": [{"id": "1", "function": {
                "name": tool, "arguments": json.dumps({"run_id": run_id})}}]}
        return {"content": done[-1]["content"]}

    monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
    monkeypatch.setattr(analyst, "_llm", scripted)
    out = client.post("/analyst/chat", headers=lead, json={"messages": [{"role": "user", "content": "why?"}]})
    assert out.status_code == 200, out.text
    return json.loads(out.json()["reply"])


def test_what_changed_and_investigate_on_two_real_boards(client, as_user, org, stores, monkeypatch):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    asset = client.post("/assets", headers=lead, json={"name": "Hexa-07", "kind": "vehicle"}).json()
    first = _ingest(client, lead, pid, stores, "sample.ulg")
    second = _ingest(client, lead, pid, stores, "px4_v6x_hexa_flight.ulg")
    for rid in (first, second):
        client.patch(f"/runs/{rid}", json={"asset_id": asset["id"]}, headers=lead)
    w = _ask(client, lead, monkeypatch, "what_changed", second)
    assert w["previous"]["run_id"] == first and w["changed"] and w["identity"]
    assert w["clean_runs_compared"] == 1 and w["never_clean"]  # parameter values never flown in a clean run
    inv = _ask(client, lead, monkeypatch, "investigate", second)
    assert inv["what_changed"]["previous"]["run_id"] == first
    assert any("Failsafe activated" in f["text"] for f in inv["findings"])
    assert inv["trends"] == []  # 2 runs: no trend claimed


def test_daily_brief_ranks_what_needs_attention(client, as_user, org, stores, monkeypatch):  # noqa: F811
    """Two real logs ingested today: the PX4 flight with a logged barometer error leads and is unreviewed; once an
    engineer records a finding on it, it is marked reviewed."""
    lead, pid = _setup(client, as_user, org)
    bad = _ingest(client, lead, pid, stores, "sample.ulg")
    _ingest(client, lead, pid, stores, "seabird_sta0860.cnv")  # clean CTD cast: counted quiet

    def brief():
        def scripted(messages, tools):
            done = [m for m in messages if m["role"] == "tool"]
            return {"content": done[-1]["content"]} if done else {"content": "", "tool_calls": [
                {"id": "1", "function": {"name": "daily_brief", "arguments": "{}"}}]}
        monkeypatch.setattr(analyst, "LLM_URL", "http://model.local/v1")
        monkeypatch.setattr(analyst, "_llm", scripted)
        return json.loads(client.post("/analyst/chat", headers=lead, json={"messages": [
            {"role": "user", "content": "what needs doing today?"}]}).json()["reply"])

    b = brief()
    top = b["needs_attention"][0]
    assert b["runs"] == 2 and b["quiet_runs"] == 1
    assert top["run_id"] == bad and top["severity"] == "critical" and not top["reviewed"]
    assert any("no barometer found" in f["text"] for f in top["findings"])
    client.post(f"/programs/{pid}/findings", headers=lead, json={"title": "Baro missing", "run_id": bad})
    assert brief()["needs_attention"][0]["reviewed"]


def test_problems_without_a_prompt(client, as_user, org, stores):  # noqa: F811
    """Ask AI > Problems: the same ranking with no question and no model (works with the LLM offline)."""
    lead, pid = _setup(client, as_user, org)
    bad = _ingest(client, lead, pid, stores, "sample.ulg")
    p = client.get("/analyst/problems", headers=lead).json()
    assert p["runs"] == 1 and p["needs_attention"][0]["run_id"] == bad
    assert any("no barometer found" in f["text"] for f in p["needs_attention"][0]["findings"])
    assert client.get("/analyst/problems").status_code == 401


def test_similar_cases_bring_back_what_engineers_recorded(client, as_user, org, stores, monkeypatch):  # noqa: F811
    """Real PX4 hexa flight with its impact incident; an engineer recorded the cause on it. A later run breaking the
    same channels gets that record back."""
    from app.db import SessionLocal
    from app.models import Run

    lead, pid = _setup(client, as_user, org)
    old = _ingest(client, lead, pid, stores, "px4_v6x_hexa_flight.ulg")
    f = client.post(f"/programs/{pid}/findings", headers=lead, json={
        "title": "Hard landing after failsafe", "run_id": old, "severity": "high",
        "body": "Arm 3 cracked on impact"}).json()
    client.post(f"/findings/{f['id']}/comments", headers=lead, json={"body": "Replaced arm 3, re-balanced props"})
    new = _ingest(client, lead, pid, stores, "sample.ulg")
    with SessionLocal() as db:  # the later run broke the same channels (the old run's own incident, real data)
        o, n = db.get(Run, uuid.UUID(old)), db.get(Run, uuid.UUID(new))
        n.meta = {**n.meta, "health": {**n.meta["health"], "findings": o.meta["health"]["findings"]}}
        db.commit()
    res = _ask(client, lead, monkeypatch, "similar_cases", new)
    case = res["cases"][0]
    assert case["run_id"] == old and case["similarity"] == 1.0
    rec = case["engineer_records"][0]
    assert rec["finding"] == "Hard landing after failsafe" and "Replaced arm 3" in rec["comments"][0]
