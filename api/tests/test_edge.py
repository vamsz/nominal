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


def test_resumable_browser_upload_on_real_log(client, as_user, org, staging):
    """A person's browser uses the same chunk store: drop the link half-way, resume, assemble, ingest."""
    lead, pid = _setup(client, as_user, org)
    data = (REAL / "sample.ulg").read_bytes()
    parts = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]
    body = {"filename": "sample.ulg", "size": len(data), "chunk_size": CHUNK, "last_modified": 1732900000,
            "name": "Bench flight"}
    up = client.post(f"/programs/{pid}/uploads", json=body, headers=lead).json()
    assert up["received"] == [] and up["chunks"] == len(parts)

    def put(u, n, blob, who=lead):
        return client.put(f"/uploads/{u}/chunks/{n}", content=blob, headers={
            **who, "x-chunk-sha256": hashlib.sha256(blob).hexdigest()})

    half = len(parts) // 2
    for n in range(half):
        assert put(up["upload_id"], n, parts[n]).status_code == 200
    bad = client.put(f"/uploads/{up['upload_id']}/chunks/{half}", content=parts[half][::-1],
                     headers={**lead, "x-chunk-sha256": hashlib.sha256(parts[half]).hexdigest()})
    assert bad.status_code == 422 and "SHA-256" in bad.text  # corrupted on the link → rejected
    other = as_user(org, "eve", "program_lead")
    assert put(up["upload_id"], half, parts[half], who=other).status_code == 404  # not their upload
    assert client.post(f"/uploads/{up['upload_id']}/complete", headers=lead).status_code == 409  # chunks missing

    again = client.post(f"/programs/{pid}/uploads", json=body, headers=lead).json()  # tab reloaded: resume
    assert again["upload_id"] == up["upload_id"] and again["received"] == list(range(half))
    for n in range(half, len(parts)):
        assert put(up["upload_id"], n, parts[n]).status_code == 200
    done = client.post(f"/uploads/{up['upload_id']}/complete", headers=lead)
    assert done.status_code == 201, done.text
    run = done.json()
    assert run["sha256"] == hashlib.sha256(data).hexdigest() and run["name"] == "Bench flight"
    assert not staging  # staged chunks removed after assembly
    worker.ingest(uuid.UUID(run["id"]))
    detail = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert detail["status"] == "ready" and detail["channels"]
    acts = [a for a in client.get("/audit", headers=as_user(org, "adm", "org_admin")).json()
            if a["action"] == "run.upload"]
    assert acts and acts[0]["detail"]["resumable"] is True

    dup = client.post(f"/programs/{pid}/uploads", json={**body, "last_modified": 1}, headers=lead).json()
    for n, blob in enumerate(parts):
        put(dup["upload_id"], n, blob)
    second = client.post(f"/uploads/{dup['upload_id']}/complete", headers=lead)
    assert second.status_code == 200 and second.json()["id"] == run["id"]  # same bytes → same run


def test_upload_limits_and_abandoned_sweep(client, as_user, org, staging):
    """ASVS V12.1 / V11: declared size capped, open uploads per user capped, abandoned chunks swept, big chunks
    refused before they are read."""
    from datetime import UTC, datetime, timedelta

    from app.db import SessionLocal
    from app.models import ChunkedUpload

    lead, pid = _setup(client, as_user, org)

    def start(i, size=CHUNK):
        return client.post(f"/programs/{pid}/uploads", headers=lead, json={
            "filename": f"f{i}.ulg", "size": size, "chunk_size": CHUNK, "last_modified": i})

    assert start(0, edge.MAX_UPLOAD + 1).status_code == 422
    ids = [start(i).json()["upload_id"] for i in range(edge.MAX_OPEN)]
    blob = (REAL / "sample.ulg").read_bytes()[:CHUNK]
    client.put(f"/uploads/{ids[0]}/chunks/0", content=blob,
               headers={**lead, "x-chunk-sha256": hashlib.sha256(blob).hexdigest()})
    assert any(k.startswith(f"{ids[0]}/") for k in staging)
    full = start(99)
    assert full.status_code == 429 and "already open" in full.text

    with SessionLocal() as db:  # the first one was left eight days ago
        db.get(ChunkedUpload, uuid.UUID(ids[0])).updated_at = datetime.now(UTC) - timedelta(days=8)
        db.commit()
    assert start(99).status_code == 200  # sweep freed a slot
    with SessionLocal() as db:
        assert db.get(ChunkedUpload, uuid.UUID(ids[0])).status == "abandoned"
    assert not any(k.startswith(f"{ids[0]}/") for k in staging)

    real = b"".join((REAL / f).read_bytes() for f in ("gopro_hero6_gps.mp4", "kenworth_t660_drive.log",
                                                       "stanag4609_day_flight.ts"))
    big = client.put(f"/uploads/{ids[1]}/chunks/0", content=real[:edge.MAX_CHUNK + 1],
                     headers={**lead, "x-chunk-sha256": "0" * 64})
    assert big.status_code == 413
