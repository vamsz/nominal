"""Run upload/ingest/query. MinIO + ClickHouse are replaced by in-memory fakes here;
the real services are exercised end-to-end by deploy/smoke.py."""

import sys
import uuid
from pathlib import Path

import pytest

from app import storage, worker

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "testdata"))
import make_testdata  # noqa: E402


class FakeStores:
    def __init__(self):
        self.objects, self.samples, self.queued = {}, {}, []

    def put_raw(self, key, f, size, sha):
        assert key not in self.objects, "raw objects are immutable"
        self.objects[key] = f.read()
        assert len(self.objects[key]) == size

    def get_raw(self, key, path):
        Path(path).write_bytes(self.objects[key])

    def delete_run_samples(self, run_id):
        self.samples = {k: v for k, v in self.samples.items() if k[0] != run_id}

    def insert_samples(self, run_id, channel_id, t_ns, v):
        self.samples[(run_id, channel_id)] = (t_ns, v)

    def insert_many(self, run_id, items):
        for cid, t, v in items:
            self.insert_samples(run_id, cid, t, v)

    def fetch_channel(self, run_id, channel_id):
        return self.samples[(run_id, channel_id)]

    def delete_channel_samples(self, run_id, ids):
        for c in ids:
            self.samples.pop((run_id, c), None)

    def downsample(self, run_id, ids, t0, t1, n):
        out = {}
        for c in ids:
            t, v = self.samples[(run_id, c)]
            m = (t >= t0) & (t <= t1)
            out[str(c)] = {"t_ns": t[m][:n].tolist(), "min": v[m][:n].tolist(), "max": v[m][:n].tolist()}
        return out


@pytest.fixture
def stores(monkeypatch):
    f = FakeStores()
    for name in ("put_raw", "get_raw", "delete_run_samples", "insert_samples", "downsample", "fetch_channel",
                 "delete_channel_samples", "insert_many"):
        monkeypatch.setattr(storage, name, getattr(f, name))
    f.refreshes = []
    monkeypatch.setattr(worker, "enqueue",
                        lambda rid, job="parse_run": (f.queued if job == "parse_run" else f.refreshes).append(rid))
    return f


@pytest.fixture
def ulog(tmp_path):
    p = tmp_path / "flight.ulg"
    make_testdata.make_ulog(p, 20)
    return p.read_bytes()


def _setup(client, as_user, org):
    lead = as_user(org, "lead", "program_lead")
    pid = client.post("/programs", json={"name": "UAS"}, headers=lead).json()["id"]
    return lead, pid


def test_upload_ingest_query_flow(client, as_user, org, stores, ulog):
    lead, pid = _setup(client, as_user, org)
    r = client.post(f"/programs/{pid}/runs", files={"file": ("Flight 7.ulg", ulog)}, data={"name": "Sortie 7"},
                    headers=lead)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["status"] == "queued" and run["format"] == "ulog" and len(run["sha256"]) == 64
    assert len(stores.queued) == 1

    # same bytes again → same run, nothing re-stored (idempotent)
    again = client.post(f"/programs/{pid}/runs", files={"file": ("copy.ulg", ulog)}, headers=lead)
    assert again.status_code == 200 and again.json()["id"] == run["id"] and again.json()["duplicate"]
    assert len(stores.objects) == 1

    assert client.get(f"/runs/{run['id']}/data?channels=x", headers=lead).status_code == 409  # not ready yet
    worker.ingest(stores.queued[0])
    worker.ingest(stores.queued[0])  # retry is idempotent
    detail = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert detail["status"] == "ready", detail["error"]
    assert detail["duration_s"] == pytest.approx(19.99, abs=0.02)
    names = {c["name"]: c for c in detail["channels"]}
    assert len(names) == 6 and len(stores.samples) == 6
    z = names["vehicle_local_position.z"]
    assert z["sample_count"] == 2000 and z["v_min"] == pytest.approx(-39.98)  # last sample at 19.99 s

    d = client.get(f"/runs/{run['id']}/data", params={"channels": z["id"], "t0": 1, "t1": 2}, headers=lead).json()
    t = d["channels"][z["id"]]["t"]
    assert t[0] == pytest.approx(1.0) and t[-1] == pytest.approx(2.0)  # relative seconds

    audit = [a["action"] for a in client.get("/audit", headers=as_user(org, "admin", "org_admin")).json()]
    assert "run.upload" in audit and "run.ingested" in audit


def test_bad_file_marks_run_failed(client, as_user, org, stores):
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", files={"file": ("x.csv", b"t,a\n0,1\nbanana,2\n")}, headers=lead).json()
    worker.ingest(stores.queued[0])
    r = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert r["status"] == "failed" and "line 3" in r["error"]


def test_run_access_control(client, as_user, org, stores, ulog):
    lead, pid = _setup(client, as_user, org)
    assert client.post(f"/programs/{pid}/runs", files={"file": ("a.mp4", b"x")}, headers=lead).status_code == 415
    run = client.post(f"/programs/{pid}/runs", files={"file": ("f.ulg", ulog)}, headers=lead).json()

    analyst = as_user(org, "ana", "analyst")
    ext = as_user(org, "ext", "external_viewer")
    for email, role in ((f"ana@{org}.in", "analyst"), (f"ext@{org}.in", "external_viewer")):
        client.post(f"/programs/{pid}/members", json={"email": email, "role": role}, headers=lead)
    assert client.get(f"/runs/{run['id']}", headers=analyst).status_code == 200
    assert client.post(f"/programs/{pid}/runs", files={"file": ("g.ulg", ulog + b"x")},
                       headers=analyst).status_code == 403
    assert client.post(f"/runs/{run['id']}/reparse", headers=analyst).status_code == 403
    assert client.get(f"/runs/{run['id']}", headers=ext).status_code == 403
    assert client.get(f"/programs/{pid}/runs", headers=ext).status_code == 403

    outsider = as_user(org + "-other", "admin", "org_admin")
    assert client.get(f"/runs/{run['id']}", headers=outsider).status_code == 404
    assert client.get(f"/programs/{pid}/runs", headers=outsider).status_code == 404


def test_can_upload_requires_and_stores_dbc(client, as_user, org, stores, tmp_path):
    lead, pid = _setup(client, as_user, org)
    log = tmp_path / "motor.log"
    make_testdata.make_candump(log, 6)
    no_dbc = client.post(f"/programs/{pid}/runs", files={"file": ("motor.log", log.read_bytes())}, headers=lead)
    assert no_dbc.status_code == 422
    r = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("motor.log", log.read_bytes()), "dbc": ("motor.dbc", make_testdata.DBC.encode())})
    assert r.status_code == 201, r.text
    assert len(stores.objects) == 2  # log + dbc, both immutable
    worker.ingest(stores.queued[-1])
    run = client.get(f"/runs/{r.json()['id']}", headers=lead).json()
    assert run["status"] == "ready", run["error"]
    units = {c["name"]: c["unit"] for c in run["channels"]}
    assert units["MotorStatus.ChamberPressure"] == "bar" and units["MotorStatus.Thrust"] == "N"


def test_tlog_upload_ingests(client, as_user, org, stores, tmp_path):
    lead, pid = _setup(client, as_user, org)
    p = tmp_path / "f.tlog"
    make_testdata.make_tlog(p, 10)
    r = client.post(f"/programs/{pid}/runs", files={"file": ("sortie.tlog", p.read_bytes())}, headers=lead).json()
    worker.ingest(stores.queued[-1])
    run = client.get(f"/runs/{r['id']}", headers=lead).json()
    assert run["status"] == "ready" and run["format"] == "tlog", run["error"]
    assert run["duration_s"] == pytest.approx(9.9, abs=0.01)


def test_connected_data_assets_tags_search_fleet(client, as_user, org, stores, tmp_path):
    lead, pid = _setup(client, as_user, org)
    a = client.post("/assets", json={"name": "UAS-07", "kind": "vehicle", "serial": "SN-0042"}, headers=lead)
    assert a.status_code == 201, a.text
    aid = a.json()["id"]
    assert client.post("/assets", json={"name": "UAS-07"}, headers=lead).status_code == 409

    runs = []
    for i in range(3):  # three flights of the same vehicle, each a bit longer
        p = tmp_path / f"f{i}.ulg"
        make_testdata.make_ulog(p, 10 + i * 5)
        r = client.post(f"/programs/{pid}/runs", files={"file": (p.name, p.read_bytes())}, headers=lead).json()
        worker.ingest(stores.queued[-1])
        assert client.patch(f"/runs/{r['id']}", json={"asset_id": aid, "tags": ["hover", " sortie ", "hover"]},
                            headers=lead).status_code == 200
        runs.append(r["id"])
    run = client.get(f"/runs/{runs[0]}", headers=lead).json()
    assert run["tags"] == ["hover", "sortie"] and run["asset_id"] == aid

    trend = client.get("/fleet/trend", params={"channel": "vehicle_local_position.z", "asset_id": aid},
                       headers=lead).json()
    assert [t["run_id"] for t in trend] == runs
    assert trend[0]["min"] > trend[2]["min"]  # longer flights climb higher (z is down-positive)
    assert all(t["mean"] is not None for t in trend)

    s = client.get("/search", params={"q": "local_pos"}, headers=lead).json()
    assert s["channels"] and s["channels"][0]["name"].startswith("vehicle_local_position")
    assert client.get("/search", params={"q": "sortie"}, headers=lead).json()["runs"]
    assert client.get("/search", params={"q": "SN-0042"}, headers=lead).json()["assets"][0]["name"] == "UAS-07"
    assert client.get("/search", params={"q": "100%_"}, headers=lead).status_code == 200  # wildcards escaped

    home = client.get("/home", headers=lead).json()
    assert home["stats"]["runs"] == 3 and home["stats"]["assets"] == 1 and len(home["recent_runs"]) == 3

    # other org sees none of it; analyst can't edit
    other = as_user(org + "-x", "admin", "org_admin")
    assert client.get("/search", params={"q": "local"}, headers=other).json()["channels"] == []
    assert client.get("/fleet/trend", params={"channel": "vehicle_local_position.z"}, headers=other).json() == []
    analyst = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert client.patch(f"/runs/{runs[0]}", json={"notes": "x"}, headers=analyst).status_code == 403
    assert client.patch(f"/runs/{runs[0]}", json={"asset_id": "00000000-0000-0000-0000-000000000000"},
                        headers=lead).status_code == 404



def test_concurrent_same_file_race_returns_existing_run(client, as_user, org, stores, ulog):
    """Two imports of identical bytes racing past the dedupe check: the loser gets the winner's run."""
    import io

    from app import ingest
    from app.db import SessionLocal
    from app.models import Run

    lead, pid = _setup(client, as_user, org)
    first = client.post(f"/programs/{pid}/runs", files={"file": ("a.ulg", ulog)}, headers=lead).json()
    real_scalar = SessionLocal.class_.scalar
    calls = {"n": 0}

    def blind_first_lookup(self, stmt, *a, **k):  # simulate losing the race: dedupe lookup sees nothing once
        calls["n"] += 1
        return None if calls["n"] == 1 else real_scalar(self, stmt, *a, **k)

    with SessionLocal() as db:
        from unittest.mock import patch
        with patch.object(SessionLocal.class_, "scalar", blind_first_lookup):
            orig = db.get(Run, uuid.UUID(first["id"]))
            run, dup = ingest.store_run(db, org_id=orig.org_id, program_id=uuid.UUID(pid), user_id=orig.created_by,
                                        filename="b.ulg", fileobj=io.BytesIO(ulog))
        assert dup is True and str(run.id) == first["id"]
