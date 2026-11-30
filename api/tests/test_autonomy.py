"""P10 Autonomy Data: label schemas, segment annotation, auto-propose on real telemetry, dataset export + lineage."""

import json

import pytest
from test_csvmap import N_PER_V, THRUST
from test_runs import REAL, _setup, stores  # noqa: F401

from app import csvmap, worker

HEXA = REAL / "px4_v6x_hexa_flight.ulg"
TRUCK = REAL / "kenworth_t660_drive.log"
DBC = REAL / "j1939_demo.dbc"


def test_px4_flight_auto_propose_review_dataset_and_export(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)

    schema = client.post(
        f"/programs/{pid}/label-schemas",
        headers=lead,
        json={
            "name": "UAV Flight Phases",
            "labels": [
                {"name": "mode:offboard", "color": "#338ced", "description": "Offboard autonomy mode"},
                {"name": "climb", "color": "#0aac23", "description": "Climb vz < -0.5 m/s"},
                {"name": "descent", "color": "#d28e05", "description": "Descent vz > 0.5 m/s"},
            ],
        },
    )
    assert schema.status_code == 201
    assert (
        client.post(
            f"/programs/{pid}/label-schemas",
            headers=lead,
            json={"name": "UAV Flight Phases", "labels": [{"name": "x"}]},
        ).status_code
        == 409
    )

    run = client.post(
        f"/programs/{pid}/runs", headers=lead, files={"file": ("hexa.ulg", HEXA.read_bytes())}
    ).json()
    worker.ingest(stores.queued[-1])
    run = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert run["status"] == "ready"

    # Auto-propose segments from real PX4 nav_state + vz
    proposed = client.post(f"/runs/{run['id']}/segments/auto-propose", headers=lead)
    assert proposed.status_code == 200, proposed.text
    segs = proposed.json()
    labels = {s["label"] for s in segs}
    assert {"mode:position", "mode:offboard", "climb", "descent"} <= labels
    offboard = next(s for s in segs if s["label"] == "mode:offboard" and (s["t1_s"] - s["t0_s"]) > 30)
    assert offboard["t0_s"] == pytest.approx(371.53, abs=0.2)
    assert offboard["t1_s"] == pytest.approx(440.54, abs=0.2)
    assert all(s["review_status"] == "draft" and s["raw_sha256"] == run["sha256"] for s in segs)

    # Idempotent: second auto-propose adds 0 duplicates
    again = client.post(f"/runs/{run['id']}/segments/auto-propose", headers=lead).json()
    assert len(again) == 0

    # Manual segment validation
    assert (
        client.post(
            f"/runs/{run['id']}/segments",
            headers=lead,
            json={"label": "hover", "t0_s": 400.0, "t1_s": 395.0},
        ).status_code
        == 422
    )
    manual = client.post(
        f"/runs/{run['id']}/segments",
        headers=lead,
        json={
            "label": "hover",
            "split": "val",
            "t0_s": 400.0,
            "t1_s": 410.0,
            "channels": ["vehicle_local_position.z", "vehicle_local_position.vz"],
        },
    ).json()

    # Cannot lock draft segments into a dataset (409)
    unapproved = client.post(
        f"/programs/{pid}/datasets",
        headers=lead,
        json={"name": "hexa-autonomy", "version": "v1", "segment_ids": [offboard["id"], manual["id"]]},
    )
    assert unapproved.status_code == 409

    # Approve selected segments
    climb = next(s for s in segs if s["label"] == "climb")
    for sid, split in ((offboard["id"], "train"), (climb["id"], "train"), (manual["id"], "val")):
        rv = client.post(
            f"/segments/{sid}/review",
            headers=lead,
            json={"review_status": "approved", "split": split},
        )
        assert rv.status_code == 200 and rv.json()["review_status"] == "approved"

    ds_res = client.post(
        f"/programs/{pid}/datasets",
        headers=lead,
        json={
            "name": "hexa-autonomy",
            "version": "v1",
            "description": "Real Pixhawk 6X flight maneuvers",
            "segment_ids": [offboard["id"], climb["id"], manual["id"]],
            "channels": ["vehicle_local_position.z", "vehicle_local_position.vz"],
        },
    )
    assert ds_res.status_code == 201, ds_res.text
    ds = ds_res.json()
    assert ds["manifest"]["segment_count"] == 3
    assert ds["manifest"]["splits"] == {"train": 2, "val": 1}
    assert ds["manifest"]["sources"][run["id"]]["sha256"] == run["sha256"]
    assert all(m["raw_sha256"] == run["sha256"] for m in ds["manifest"]["segments"])

    # Locked segment cannot be deleted
    assert client.delete(f"/segments/{manual['id']}", headers=lead).status_code == 409

    # Export JSON and JSONL with real sliced samples
    exp_json = client.get(f"/datasets/{ds['id']}/export.json", headers=lead)
    assert exp_json.status_code == 200
    body = exp_json.json()
    assert len(body["segments"]) == 3
    seg_hover = next(s for s in body["segments"] if s["label"] == "hover")
    assert seg_hover["raw_sha256"] == run["sha256"]
    z_series = seg_hover["series"]["vehicle_local_position.z"]
    assert z_series["unit"] == "m" and len(z_series["t_s"]) > 50
    assert all(400.0 <= t <= 410.0 for t in z_series["t_s"])
    assert min(z_series["v"]) < -5.0  # drone was ~20 m up (NED z < 0)

    exp_jsonl = client.get(f"/datasets/{ds['id']}/export.jsonl", headers=lead)
    assert exp_jsonl.status_code == 200
    lines = [json.loads(line) for line in exp_jsonl.text.strip().splitlines()]
    assert len(lines) == 3 and {ln["label"] for ln in lines} == {"mode:offboard", "climb", "hover"}

    # Resampled dataset export (10 Hz)
    ds_resamp = client.post(
        f"/programs/{pid}/datasets",
        headers=lead,
        json={
            "name": "hexa-autonomy",
            "version": "v2-10hz",
            "segment_ids": [manual["id"]],
            "channels": ["vehicle_local_position.z"],
            "sample_rate_hz": 10.0,
        },
    ).json()
    exp2 = client.get(f"/datasets/{ds_resamp['id']}/export.json", headers=lead).json()
    t_resamp = exp2["segments"][0]["series"]["vehicle_local_position.z"]["t_s"]
    assert 95 <= len(t_resamp) <= 105  # 10 s at 10 Hz


def test_kenworth_truck_and_hanaro_auto_propose(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    truck = client.post(
        f"/programs/{pid}/runs",
        headers=lead,
        files={"file": ("truck.log", TRUCK.read_bytes()), "dbc": ("j1939.dbc", DBC.read_bytes())},
    ).json()
    worker.ingest(stores.queued[-1])

    proposed = client.post(f"/runs/{truck['id']}/segments/auto-propose", headers=lead).json()
    labels = {s["label"] for s in proposed}
    assert {"overspeed", "hard_braking"} <= labels
    braking = [s for s in proposed if s["label"] == "hard_braking"]
    assert any(s["t0_s"] <= 89.5 <= s["t1_s"] for s in braking)  # real ABS stop around 88-89 s

    # Real static fire burn auto-proposal
    g = csvmap.guess(THRUST.read_bytes()[: csvmap.HEAD])["mapping"]
    sf = client.post(
        f"/programs/{pid}/runs",
        headers=lead,
        files={"file": (THRUST.name, THRUST.read_bytes())},
        data={"mapping": json.dumps({**g, "columns": [{"index": 1, "name": "Thrust", "unit": "N", "scale": N_PER_V}]})},
    ).json()
    worker.ingest(stores.queued[-1])
    sf_segs = client.post(f"/runs/{sf['id']}/segments/auto-propose", headers=lead).json()
    assert len(sf_segs) == 1 and sf_segs[0]["label"] == "motor_burn"
    assert 3.8 <= (sf_segs[0]["t1_s"] - sf_segs[0]["t0_s"]) <= 4.5


def test_autonomy_rbac_org_isolation_and_audit(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    ana = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", headers=lead, json={"email": f"ana@{org}.in", "role": "analyst"})
    outsider = as_user(org + "-x", "admin", "org_admin")

    run = client.post(
        f"/programs/{pid}/runs", headers=lead, files={"file": ("s.ulg", (REAL / "sample.ulg").read_bytes())}
    ).json()
    worker.ingest(stores.queued[-1])
    seg = client.post(
        f"/runs/{run['id']}/segments", headers=lead, json={"label": "bench", "t0_s": 10.0, "t1_s": 20.0}
    ).json()

    # Cross-org 404
    assert client.get(f"/runs/{run['id']}/segments", headers=outsider).status_code == 404
    assert (
        client.post(
            f"/segments/{seg['id']}/review", headers=outsider, json={"review_status": "approved"}
        ).status_code
        == 404
    )

    # Analyst can read but not mutate
    assert client.get("/autonomy/segments", headers=ana).status_code == 200
    assert client.post(f"/runs/{run['id']}/segments/auto-propose", headers=ana).status_code == 403
    assert (
        client.post(f"/segments/{seg['id']}/review", headers=ana, json={"review_status": "approved"}).status_code
        == 403
    )

    admin = as_user(org, "admin", "org_admin")
    actions = {a["action"] for a in client.get("/audit", headers=admin).json()}
    assert "autonomy.segment.create" in actions
