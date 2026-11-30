"""Edge agent protocol on a real PX4 log (sample.ulg): a registered device signs every request, sends the file in
SHA-256-checked chunks, survives a dropped link (resume), and the assembled file enters the normal ingest path."""

import base64
import hashlib
import time
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from test_runs import REAL, _setup, stores  # noqa: F401

from app import edge, storage, worker

CHUNK = 64 * 1024


@pytest.fixture
def staging(monkeypatch, stores):  # noqa: F811
    chunks: dict[str, bytes] = {}
    monkeypatch.setattr(storage, "put_chunk", lambda k, b: chunks.__setitem__(k, b))
    monkeypatch.setattr(storage, "get_chunk", lambda k: chunks[k])
    monkeypatch.setattr(storage, "delete_chunks", lambda p: [chunks.pop(k) for k in list(chunks) if k.startswith(p)])
    return chunks


class Agent:
    def __init__(self, client, key=None):
        self.client, self.key = client, key or Ed25519PrivateKey.generate()
        self.pub = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
        self.did = edge.device_id_of(self.pub)

    def call(self, method, path, body=b"", ts=None, headers=None, sign_with=None):
        ts = str(int(ts if ts is not None else time.time()))
        sig = (sign_with or self.key).sign(edge.signing_string(method, path, ts, body))
        h = {
            "x-device": self.did,
            "x-timestamp": ts,
            "x-signature": base64.b64encode(sig).decode(),
            **({"content-type": "application/json"} if body[:1] == b"{" else {}),
            **(headers or {}),
        }
        return self.client.request(method, path, content=body, headers=h)


def test_signed_chunked_upload_resumes_and_ingests(client, as_user, org, staging):
    lead, pid = _setup(client, as_user, org)
    agent = Agent(client)
    assert agent.call("GET", "/edge/ping").status_code == 401  # not registered yet
    reg = client.post(
        f"/programs/{pid}/devices", json={"name": "Range-3 edge box", "public_key": agent.pub}, headers=lead
    )
    assert reg.status_code == 201 and reg.json()["device_id"] == agent.did
    assert agent.call("GET", "/edge/ping").json()["name"] == "Range-3 edge box"

    data = (REAL / "sample.ulg").read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    n = -(-len(data) // CHUNK)
    meta = f'{{"filename": "sortie_7.ulg", "size": {len(data)}, "sha256": "{sha}", "chunk_size": {CHUNK}}}'.encode()
    up = agent.call("POST", "/edge/uploads", meta).json()
    uid = up["upload_id"]
    assert up["chunks"] == n and up["received"] == []

    def put(i, payload=None):
        part = data[i * CHUNK : (i + 1) * CHUNK]
        return agent.call(
            "PUT",
            f"/edge/uploads/{uid}/chunks/{i}",
            payload or part,
            headers={"x-chunk-sha256": hashlib.sha256(part).hexdigest()},
        )

    for i in range(n // 2):
        assert put(i).status_code == 200
    bad = bytearray(data[(n // 2) * CHUNK : (n // 2 + 1) * CHUNK])
    bad[100] ^= 0xFF  # a bit flipped on a noisy range link
    assert put(n // 2, bytes(bad)).status_code == 422
    assert agent.call("POST", f"/edge/uploads/{uid}/complete").status_code == 409  # chunks missing

    # link drops; the agent restarts and asks again: it resumes from the chunks already stored
    again = agent.call("POST", "/edge/uploads", meta).json()
    assert again["upload_id"] == uid and again["received"] == list(range(n // 2))
    for i in range(n // 2, n):
        assert put(i).status_code == 200
    done = agent.call("POST", f"/edge/uploads/{uid}/complete").json()
    assert done["status"] == "complete" and done["run_id"] and not staging  # staging cleaned
    worker.ingest(uuid.UUID(str(done["run_id"])))
    run = client.get(f"/runs/{done['run_id']}", headers=lead).json()
    assert run["status"] == "ready" and run["sha256"] == sha and len(run["channels"]) == 288
    assert agent.call("POST", "/edge/uploads", meta).json()["duplicate"]  # resent later: nothing to do

    audit = client.get("/audit", headers=as_user(org, "adm", "org_admin")).json()
    assert {"device.register", "edge.upload.start", "edge.upload.complete"} <= {a["action"] for a in audit}
    assert any(a["actor_sub"] == f"device:{agent.did}" for a in audit)
    devs = client.get(f"/programs/{pid}/devices", headers=lead).json()
    assert devs[0]["uploads"][0]["status"] == "complete" and devs[0]["last_seen_at"]


def test_forged_stale_and_revoked_requests_are_refused(client, as_user, org, staging):
    lead, pid = _setup(client, as_user, org)
    agent = Agent(client)
    d = client.post(f"/programs/{pid}/devices", json={"name": "box", "public_key": agent.pub}, headers=lead).json()
    assert agent.call("GET", "/edge/ping", sign_with=Ed25519PrivateKey.generate()).status_code == 401  # forged
    assert agent.call("GET", "/edge/ping", ts=time.time() - 3600).status_code == 401  # replayed an hour later
    assert client.get("/edge/ping").status_code == 401  # unsigned
    assert (
        client.post(f"/programs/{pid}/devices", json={"name": "dup", "public_key": agent.pub}, headers=lead).status_code
        == 409
    )
    client.post(f"/devices/{d['id']}/revoke", headers=lead)
    assert agent.call("GET", "/edge/ping").status_code == 401
    ana = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert (
        client.post(
            f"/programs/{pid}/devices", json={"name": "x", "public_key": Agent(client).pub}, headers=ana
        ).status_code
        == 403
    )
