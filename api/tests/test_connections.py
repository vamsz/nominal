"""Connections: API keys, webhooks (HMAC, retries, Slack format), SSRF guard, PX4 / URL imports."""

import hashlib
import hmac
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from test_runs import _setup, stores  # noqa: F401

from app import connections, worker

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real" / "sample.ulg"


def _key(client, h, pid, role="test_engineer"):
    r = client.post(f"/programs/{pid}/api-keys", json={"name": "rig-01", "role": role}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def test_api_key_is_a_scoped_service_account(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    other_pid = client.post("/programs", json={"name": "Other"}, headers=lead).json()["id"]
    analyst = as_user(org, "ana", "analyst")
    assert client.post(f"/programs/{pid}/api-keys", json={"name": "x"}, headers=analyst).status_code == 404
    k = _key(client, lead, pid)
    assert k["token"].startswith("rlk_") and "token" not in client.get(f"/programs/{pid}/api-keys",
                                                                        headers=lead).json()[0]
    bot = {"authorization": f"Bearer {k['token']}"}
    assert [p["id"] for p in client.get("/programs", headers=bot).json()] == [pid]  # only its program
    assert client.get(f"/programs/{other_pid}/runs", headers=bot).status_code == 404
    up = client.post(f"/programs/{pid}/runs", files={"file": ("sample.ulg", REAL.read_bytes())}, headers=bot)
    assert up.status_code == 201, up.text
    assert client.get("/audit", headers=bot).status_code == 403  # never an admin
    assert client.post(f"/programs/{pid}/api-keys", json={"name": "y"}, headers=bot).status_code == 403

    ro = {"authorization": f"Bearer {_key(client, lead, pid, 'analyst')['token']}"}
    assert client.get(f"/runs/{up.json()['id']}", headers=ro).status_code == 200
    real_csv = (REAL.parent / "sample_imu.csv").read_bytes()
    assert client.post(f"/programs/{pid}/runs", files={"file": ("imu.csv", real_csv)}, headers=ro).status_code == 403

    tampered = {"authorization": f"Bearer {k['token'][:-3]}abc"}
    assert client.get("/programs", headers=tampered).status_code == 401
    assert client.delete(f"/api-keys/{k['id']}", headers=lead).status_code == 204
    assert client.get("/programs", headers=bot).status_code == 401  # revoked

    outsider = as_user(org + "-x", "admin", "org_admin")
    assert client.get(f"/programs/{pid}/api-keys", headers=outsider).status_code == 404
    actions = {a["action"] for a in client.get("/audit", headers=as_user(org, "admin", "org_admin")).json()}
    assert {"apikey.create", "apikey.revoke", "run.upload"} <= actions


@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "http://localhost:8080/", "http://169.254.169.254/latest",
                                 "ftp://example.com/x", "http://[::1]/", "http://0.0.0.0/"])
def test_ssrf_guard_blocks(url):
    with pytest.raises(ValueError):
        connections.check_url(url)


def test_ssrf_guard_allows_lan_and_public():
    assert connections.check_url("http://10.20.0.5/hook")  # on-prem Jira / Slack proxy live on the LAN
    assert connections.check_url("https://192.168.1.10/x")


class _Receiver(BaseHTTPRequestHandler):
    got, status = [], 200

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["content-length"]))
        type(self).got.append(({k.lower(): v for k, v in self.headers.items()}, body))
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def receiver(monkeypatch):
    _Receiver.got, _Receiver.status = [], 200
    srv = HTTPServer(("127.0.0.1", 0), _Receiver)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(connections, "check_url", lambda u: u)  # test receiver is on loopback
    yield f"http://127.0.0.1:{srv.server_port}/hook"
    srv.shutdown()


def test_webhooks_signed_events_and_retries(client, as_user, org, stores, receiver):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    hook = client.post(f"/programs/{pid}/webhooks", headers=lead, json={
        "name": "QA bot", "url": receiver, "events": ["run.ready", "checks.failed", "finding.created"]})
    assert hook.status_code == 201, hook.text
    secret = hook.json()["secret"]
    plan = client.post(f"/programs/{pid}/test-plans", json={"name": "Bench"}, headers=lead).json()
    client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={
                "scope": "program", "code": "TP-STILL", "title": "still",
                "limits": [{"channel": "sensor_combined.accelerometer_m_s2[2]", "kind": "range", "lo": -10.3,
                            "hi": -9.3}]})
    queued = []
    monkeypatch_enqueue = worker.enqueue
    worker.enqueue = lambda i, job="parse_run": (queued.append(i) if job == "deliver_webhook"
                                                 else monkeypatch_enqueue(i, job))
    try:
        client.post(f"/programs/{pid}/runs", files={"file": ("sample.ulg", REAL.read_bytes())}, headers=lead)
        worker.ingest(stores.queued[-1])
        assert len(queued) == 2  # run.ready + checks.failed, queued in the same transaction (outbox)
        for d in queued:
            assert connections.deliver_once(d) is True
    finally:
        worker.enqueue = monkeypatch_enqueue
    events = {}
    for headers, body in _Receiver.got:
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        assert headers["x-redline-signature"] == f"sha256={expected}"  # receiver can verify authenticity
        events[headers["x-redline-event"]] = json.loads(body)["data"]
    assert events["checks.failed"]["failures"][0]["test_point"] == "TP-STILL"
    assert events["run.ready"]["checks_failed"] == 1 and "/#/runs/" in events["run.ready"]["url"]

    _Receiver.status = 500  # receiver down → retried, then marked failed after 6 attempts
    r = client.post(f"/webhooks/{hook.json()['id']}/test", headers=lead).json()
    results = [connections.deliver_once(r["delivery_id"]) for _ in range(6)]
    assert results == [False] * 5 + [True]
    d = client.get(f"/webhooks/{hook.json()['id']}/deliveries", headers=lead).json()[0]
    assert d["status"] == "failed" and d["attempts"] == 6 and d["response_code"] == 500


def test_slack_format(client, as_user, org, receiver, monkeypatch):
    monkeypatch.setattr(worker, "enqueue", lambda *a, **k: None)
    lead, pid = _setup(client, as_user, org)
    h = client.post(f"/programs/{pid}/webhooks", headers=lead, json={
        "name": "slack", "url": receiver, "events": ["run.ready"], "format": "slack"}).json()
    r = client.post(f"/webhooks/{h['id']}/test", headers=lead).json()
    assert connections.deliver_once(r["delivery_id"])
    assert "text" in json.loads(_Receiver.got[-1][1])


class _FakeResp(io.BytesIO):
    def __init__(self, data, headers):
        super().__init__(data)
        self.headers, self.status = headers, 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_px4_import_with_provenance_and_dedupe(client, as_user, org, stores, monkeypatch):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    log_id = "4ce68120-7d92-42e5-84a3-033258e82361"
    monkeypatch.setattr(connections, "check_url", lambda u: u)
    monkeypatch.setattr(connections._opener, "open", lambda req, timeout=None: _FakeResp(
        REAL.read_bytes(), {"content-disposition": "attachment; filename=log_42_2026-11-29.ulg"}))
    imps = []
    monkeypatch.setattr(worker, "enqueue", lambda i, job="parse_run": (imps if job == "run_import"
                                                                       else stores.queued).append(i))
    assert client.post(f"/programs/{pid}/imports", headers=lead,
                       json={"source": "px4_review", "ref": "not-a-uuid"}).status_code == 422
    r = client.post(f"/programs/{pid}/imports", headers=lead, json={"source": "px4_review", "ref": log_id,
                                                                     "name": "Quad mission 2026-11-29"})
    assert r.status_code == 202
    connections.run_import(imps[-1])
    imp = client.get(f"/programs/{pid}/imports", headers=lead).json()[0]
    assert imp["status"] == "done", imp["error"]
    worker.ingest(stores.queued[-1])
    run = client.get(f"/runs/{imp['run_id']}", headers=lead).json()
    assert run["status"] == "ready" and run["name"] == "Quad mission 2026-11-29"
    assert run["filename"] == "log_42_2026-11-29.ulg"

    client.post(f"/programs/{pid}/imports", headers=lead, json={"source": "px4_review", "ref": log_id})
    connections.run_import(imps[-1])  # same bytes → same run, nothing re-stored
    assert client.get(f"/programs/{pid}/imports", headers=lead).json()[0]["run_id"] == imp["run_id"]


def test_px4_search_parses_real_response(client, as_user, org, monkeypatch):
    """A real review.px4.io search response (captured by testdata/fetch_real.py), served through the connector."""
    raw = (REAL.parent / "px4_review_search.json").read_bytes()
    rows = json.loads(raw)["data"]
    monkeypatch.setattr(connections._opener, "open", lambda req, timeout=None: _FakeResp(raw, {}))
    res = client.get("/connectors/px4/search?q=hexarotor&limit=10",
                     headers=as_user(org, "lead", "program_lead")).json()
    assert len(res) == len(rows) == 10
    first = res[0]
    assert first["log_id"] == "68e04c81-0be3-45aa-b0d9-c6a2fa3b5374" and first["vehicle"] == "Hexarotor"
    assert (first["hardware"], first["software"], first["duration"]) == ("PX4_FMU_V6X", "v1.17.0", "1m33s")
    assert first["url"] == "https://review.px4.io/plot_app?log=68e04c81-0be3-45aa-b0d9-c6a2fa3b5374"
    assert all(len(r["log_id"]) == 36 and r["url"].endswith(r["log_id"]) for r in res)
