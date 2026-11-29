"""Config Tracker on real PX4 logs: identity + every parameter captured at ingest, in-flight changes, diff between
two real boards (checked against pyulog), "previous run on this vehicle", access control."""

from pyulog import ULog
from test_runs import REAL, _setup, stores  # noqa: F401

from app import worker


def _num(v):
    return v if isinstance(v, int) else round(float(v), 7)


def _ingest(client, lead, pid, stores, name):  # noqa: F811
    r = client.post(f"/programs/{pid}/runs", files={"file": (name, (REAL / name).read_bytes())}, headers=lead).json()
    worker.ingest(stores.queued[-1])
    return r["id"]


def test_config_and_diff_between_two_real_boards(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    a = _ingest(client, lead, pid, stores, "sample.ulg")                     # AUAV-X2.1
    b = _ingest(client, lead, pid, stores, "sample_appended_multiple.ulg")   # Pixhawk 4 Pro
    cfg = client.get(f"/runs/{a}/config", headers=lead).json()
    ref = ULog(str(REAL / "sample.ulg"))
    assert cfg["captured"] and cfg["identity"]["hardware"] == "AUAV_X21"
    assert len(cfg["parameters"]) == len(ref.initial_parameters) == 493
    assert [c["name"] for c in cfg["changes"]] == [n for _, n, _ in ref.changed_parameters]  # 6 in-flight changes

    d = client.get(f"/runs/{a}/config/diff", params={"against": b}, headers=lead).json()
    pa = {k: _num(v) for k, v in ref.initial_parameters.items()}
    pb = {k: _num(v) for k, v in ULog(str(REAL / "sample_appended_multiple.ulg")).initial_parameters.items()}
    assert len(d["changed"]) == sum(1 for k in pa.keys() & pb.keys() if pa[k] != pb[k])
    assert (len(d["only_this"]), len(d["only_other"])) == (65, 322)
    assert {x["field"] for x in d["identity"]} >= {"hardware"}  # different boards
    assert all(x["this"] != x["other"] for x in d["changed"])


def test_previous_run_on_same_vehicle_and_access(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    asset = client.post("/assets", headers=lead, json={"name": "AUAV bench", "kind": "vehicle"}).json()
    first = _ingest(client, lead, pid, stores, "sample.ulg")
    second = _ingest(client, lead, pid, stores, "px4_v6x_hexa_flight.ulg")
    assert client.get(f"/runs/{second}/config/diff?against=previous", headers=lead).status_code == 404  # no link yet
    for rid in (first, second):
        client.patch(f"/runs/{rid}", json={"asset_id": asset["id"]}, headers=lead)
    assert client.get(f"/runs/{second}/config", headers=lead).json()["previous"]["run_id"] == first
    d = client.get(f"/runs/{second}/config/diff?against=previous", headers=lead).json()
    assert d["other"]["run_id"] == first and d["changed"] and d["identity"]
    assert client.get(f"/runs/{second}/config/diff?against=nope", headers=lead).status_code == 422
    outsider = as_user(org + "-x", "admin", "org_admin")
    assert client.get(f"/runs/{second}/config", headers=outsider).status_code == 404
