"""Defense Apps (Flight Test Cards, FRACAS, Calibration Manager, HIL Bench Manager) on real recordings."""

from datetime import UTC, datetime, timedelta

from test_runs import REAL, _setup, stores  # noqa: F401

from app import worker

SAMPLE = REAL / "sample.ulg"
HEXA = REAL / "px4_v6x_hexa_flight.ulg"


def _ingest_ulg(client, headers, pid, fake_stores, path, name, asset_id=None):
    r = client.post(
        f"/programs/{pid}/runs",
        headers=headers,
        files={"file": (path.name, path.read_bytes())},
        data={"name": name},
    )
    assert r.status_code in (200, 201), r.text
    run = r.json()
    if run["status"] == "queued":
        worker.ingest(fake_stores.queued[-1])
    if asset_id:
        client.patch(f"/runs/{run['id']}", headers=headers, json={"asset_id": asset_id})
    return client.get(f"/runs/{run['id']}", headers=headers).json()


def test_flight_test_card_lifecycle_and_sync_checks(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Sortie 1 IMU Check"}).json()
    client.post(
        f"/test-plans/{plan['id']}/test-points",
        headers=lead,
        json={
            "code": "TP-1G",
            "title": "Z accel within ±1 g",
            "conditions": "Bench handling",
            "limits": [{"channel": "sensor_combined.accelerometer_m_s2[2]", "kind": "range", "lo": -19.62, "hi": 0.0}],
        },
    )
    client.post(
        f"/test-plans/{plan['id']}/test-points",
        headers=lead,
        json={
            "code": "TP-STILL",
            "title": "Z accel stationary ±0.5",
            "conditions": "Static",
            "limits": [
                {"channel": "sensor_combined.accelerometer_m_s2[2]", "kind": "range", "lo": -10.31, "hi": -9.31}
            ],
        },
    )

    card_res = client.post(
        f"/programs/{pid}/test-cards",
        headers=lead,
        json={
            "card_number": "FTC-001",
            "title": "AUAV-X2.1 Bench Sortie",
            "plan_id": plan["id"],
            "pilot": "Maj. Rao",
            "conductor": "Capt. Nair",
            "weather_limits": "Wind < 15 kt",
            "abort_criteria": "IMU saturation > 2 g",
            "preflight_items": [{"item": "IMU cal verified", "checked": True}],
        },
    )
    assert card_res.status_code == 201, card_res.text
    card = card_res.json()
    assert card["status"] == "draft"
    assert [p["code"] for p in card["points"]] == ["TP-1G", "TP-STILL"]
    dup = client.post(
        f"/programs/{pid}/test-cards", headers=lead, json={"card_number": "FTC-001", "title": "dup"}
    )
    assert dup.status_code == 409

    # State machine: draft -> briefed -> active -> debriefed -> closed
    bad = client.post(f"/test-cards/{card['id']}/transition", headers=lead, json={"status": "closed"})
    assert bad.status_code == 409
    for st in ("briefed", "active"):
        tr = client.post(f"/test-cards/{card['id']}/transition", headers=lead, json={"status": st})
        assert tr.json()["status"] == st

    run = _ingest_ulg(client, lead, pid, stores, SAMPLE, "Bench Run")
    synced = client.post(f"/test-cards/{card['id']}/sync-checks", headers=lead, json={"run_id": run["id"]}).json()
    pts = {p["code"]: p["status"] for p in synced["points"]}
    assert pts == {"TP-1G": "pass", "TP-STILL": "fail"}

    for st in ("debriefed", "closed"):
        tr = client.post(f"/test-cards/{card['id']}/transition", headers=lead, json={"status": st})
        assert tr.json()["status"] == st

    html = client.get(f"/test-cards/{card['id']}/print.html", headers=lead)
    assert html.status_code == 200 and "FTC-001" in html.text and run["sha256"] in html.text


def test_fracas_state_machine_retest_and_waiver(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    asset = client.post("/assets", headers=lead, json={"name": "Hexa-01", "kind": "vehicle", "serial": "HX-1"}).json()
    fail_run = _ingest_ulg(client, lead, pid, stores, SAMPLE, "Failure Run", asset["id"])
    retest_run = _ingest_ulg(client, lead, pid, stores, HEXA, "Retest Flight", asset["id"])
    queued_run = client.post(
        f"/programs/{pid}/runs",
        headers=lead,
        files={"file": ("appended.ulg", (REAL / "sample_appended_multiple.ulg").read_bytes())},
    ).json()

    fr = client.post(
        f"/programs/{pid}/fracas",
        headers=lead,
        json={
            "title": "Barometer missing on AUAV-X2.1 boot",
            "severity": "critical",
            "asset_id": asset["id"],
            "failure_run_id": fail_run["id"],
            "t0_s": 1.0,
            "t1_s": 5.0,
            "failure_mode": "no barometer found error logged",
            "owner": f"lead@{org}.in",
        },
    ).json()
    assert fr["code"] == "FRACAS-001" and fr["status"] == "open"

    # Enforce sequential state machine + required fields
    assert client.post(f"/fracas/{fr['id']}/transition", headers=lead, json={"status": "closed"}).status_code == 409
    assert client.post(f"/fracas/{fr['id']}/transition", headers=lead, json={"status": "root_cause"}).status_code == 200
    assert (
        client.post(f"/fracas/{fr['id']}/transition", headers=lead, json={"status": "corrective_action"}).status_code
        == 409
    )
    assert (
        client.post(
            f"/fracas/{fr['id']}/transition",
            headers=lead,
            json={"status": "corrective_action", "root_cause": "Baro SPI solder bridge"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/fracas/{fr['id']}/transition",
            headers=lead,
            json={"status": "retest", "corrective_action": "Reworked SPI bus & flashed v1.17"},
        ).status_code
        == 200
    )
    # Queued run cannot close FRACAS
    assert (
        client.post(
            f"/fracas/{fr['id']}/transition",
            headers=lead,
            json={"status": "closed", "retest_run_id": queued_run["id"]},
        ).status_code
        == 409
    )
    # Closing without retest_run_id or waiver_reason fails
    assert client.post(f"/fracas/{fr['id']}/transition", headers=lead, json={"status": "closed"}).status_code == 409

    closed = client.post(
        f"/fracas/{fr['id']}/transition",
        headers=lead,
        json={"status": "closed", "retest_run_id": retest_run["id"]},
    ).json()
    assert closed["status"] == "closed" and closed["closed_by"] == f"lead@{org}.in"

    rep = client.get(f"/fracas/{fr['id']}/report.html", headers=lead)
    assert rep.status_code == 200 and fail_run["sha256"] in rep.text and retest_run["sha256"] in rep.text

    # Second FRACAS closed via audited waiver
    fr2 = client.post(f"/programs/{pid}/fracas", headers=lead, json={"title": "Minor telemetry glitch"}).json()
    assert fr2["code"] == "FRACAS-002"
    client.post(f"/fracas/{fr2['id']}/transition", headers=lead, json={"status": "root_cause"})
    client.post(
        f"/fracas/{fr2['id']}/transition",
        headers=lead,
        json={"status": "corrective_action", "root_cause": "RF fade", "corrective_action": "Higher gain antenna"},
    )
    waived = client.post(
        f"/fracas/{fr2['id']}/transition",
        headers=lead,
        json={"status": "closed", "waiver_reason": "Acceptable on bench range; verified in next block"},
    )
    assert waived.status_code == 200 and waived.json()["status"] == "closed"
    admin = as_user(org, "admin", "org_admin")
    audit = client.get("/audit", headers=admin).json()
    waiver_events = [a for a in audit if a["action"] == "fracas.close" and a["detail"].get("waiver_reason")]
    assert len(waiver_events) == 1


def test_calibration_manager_blocks_and_overrides_procedure(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    eng = as_user(org, "eng", "test_engineer")
    client.post(f"/programs/{pid}/members", headers=lead, json={"email": f"eng@{org}.in", "role": "test_engineer"})

    asset = client.post("/assets", headers=lead, json={"name": "AUAV-21", "kind": "vehicle", "serial": "SN-21"}).json()
    run = _ingest_ulg(client, lead, pid, stores, SAMPLE, "Cal Test Run", asset["id"])
    proc = client.post(
        f"/programs/{pid}/procedures",
        headers=lead,
        json={"name": "Bench Checkout", "steps": [{"title": "Power on", "expected": "Nominal"}]},
    ).json()

    now = datetime.now(UTC)
    active_cert = client.post(
        f"/programs/{pid}/calibrations",
        headers=lead,
        json={
            "sensor_name": "Primary IMU",
            "serial_number": "IMU-01",
            "channel_pattern": "sensor_combined.*",
            "cert_number": "CAL-2026-01",
            "lab_name": "NABL Lab",
            "uncertainty": "±0.1%",
            "calibrated_at": (now - timedelta(days=30)).isoformat(),
            "expires_at": (now + timedelta(days=335)).isoformat(),
            "asset_id": asset["id"],
        },
    )
    assert active_cert.status_code == 201

    exp_cert = client.post(
        f"/programs/{pid}/calibrations",
        headers=lead,
        json={
            "sensor_name": "Baro Alt",
            "serial_number": "BARO-09",
            "channel_pattern": "vehicle_air_data.*",
            "cert_number": "CAL-2025-99",
            "calibrated_at": (now - timedelta(days=400)).isoformat(),
            "expires_at": (now - timedelta(days=10)).isoformat(),
            "asset_id": asset["id"],
        },
    ).json()
    assert exp_cert["effective_status"] == "expired" and exp_cert["is_expired"] is True

    chk = client.get(f"/programs/{pid}/calibration-check?run_id={run['id']}", headers=lead).json()
    assert chk["ok"] is False and len(chk["expired"]) == 1 and len(chk["valid"]) == 1
    assert len(chk["missing_channels"]) > 0

    # Procedure execution blocked by expired calibration (409)
    blocked = client.post(f"/runs/{run['id']}/executions", headers=eng, json={"procedure_id": proc["id"]})
    assert blocked.status_code == 409 and "CAL-2025-99" in blocked.text

    # Engineer cannot override expired calibration (403)
    eng_ov = client.post(
        f"/runs/{run['id']}/executions",
        headers=eng,
        json={"procedure_id": proc["id"], "override_expired": True},
    )
    assert eng_ov.status_code == 403

    # Program lead CAN override (201) + audited
    lead_ov = client.post(
        f"/runs/{run['id']}/executions",
        headers=lead,
        json={"procedure_id": proc["id"], "override_expired": True},
    )
    assert lead_ov.status_code == 201
    admin = as_user(org, "admin", "org_admin")
    actions = {a["action"] for a in client.get("/audit", headers=admin).json()}
    assert "calibration.override" in actions

    # Revoking the expired cert marks it revoked
    rev = client.post(f"/calibrations/{exp_cert['id']}/revoke", headers=lead).json()
    assert rev["effective_status"] == "revoked"


def test_hil_bench_bookings_overlap_and_flight_compare(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    bench = client.post(
        "/hil/benches",
        headers=lead,
        json={"name": "HIL-Rig-Alpha", "location": "Bay 3", "hardware_stack": "Pixhawk 6X + Gazebo"},
    )
    assert bench.status_code == 201
    bid = bench.json()["id"]

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    bk1 = client.post(
        f"/programs/{pid}/hil-bookings",
        headers=lead,
        json={
            "bench_id": bid,
            "title": "PX4 v1.17 HIL checkout",
            "firmware_version": "v1.17.0-rc1",
            "start_at": t0.isoformat(),
            "end_at": (t0 + timedelta(hours=2)).isoformat(),
        },
    )
    assert bk1.status_code == 201

    # Overlap rejected with 409
    overlap = client.post(
        f"/programs/{pid}/hil-bookings",
        headers=lead,
        json={
            "bench_id": bid,
            "title": "Conflicting slot",
            "start_at": (t0 + timedelta(hours=1)).isoformat(),
            "end_at": (t0 + timedelta(hours=3)).isoformat(),
        },
    )
    assert overlap.status_code == 409

    # Adjacent non-overlapping slot succeeds
    bk2 = client.post(
        f"/programs/{pid}/hil-bookings",
        headers=lead,
        json={
            "bench_id": bid,
            "title": "Afternoon slot",
            "start_at": (t0 + timedelta(hours=2)).isoformat(),
            "end_at": (t0 + timedelta(hours=4)).isoformat(),
        },
    )
    assert bk2.status_code == 201

    # Link two real PX4 runs and compute HIL-vs-flight comparison
    r_hil = _ingest_ulg(client, lead, pid, stores, SAMPLE, "HIL Bench Run")
    r_flt = _ingest_ulg(client, lead, pid, stores, HEXA, "Real Hexa Flight")
    patched = client.patch(
        f"/hil-bookings/{bk1.json()['id']}",
        headers=lead,
        json={"run_id": r_hil["id"], "flight_compare_run_id": r_flt["id"], "status": "completed"},
    )
    assert patched.status_code == 200
    cmp_res = client.get(f"/hil-bookings/{bk1.json()['id']}/compare", headers=lead)
    assert cmp_res.status_code == 200
    cmp_data = cmp_res.json()
    assert cmp_data["hil_run"]["sha256"] == r_hil["sha256"]
    assert cmp_data["flight_run"]["sha256"] == r_flt["sha256"]
    assert cmp_data["shared_channels"] >= 1
    assert all(ch["rms_error"] >= 0 and ch["peak_diff"] >= ch["rms_error"] - 1e-9 for ch in cmp_data["channels"])


def test_defense_rbac_and_org_isolation(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    ana = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", headers=lead, json={"email": f"ana@{org}.in", "role": "analyst"})
    outsider = as_user(org + "-other", "lead2", "org_admin")

    card = client.post(
        f"/programs/{pid}/test-cards", headers=lead, json={"card_number": "FTC-9", "title": "RBAC"}
    ).json()
    fr = client.post(f"/programs/{pid}/fracas", headers=lead, json={"title": "RBAC FRACAS"}).json()
    bench = client.post("/hil/benches", headers=lead, json={"name": "HIL-RBAC"}).json()

    # Analyst reads (200) but cannot write (403)
    assert client.get(f"/programs/{pid}/test-cards", headers=ana).status_code == 200
    assert (
        client.post(f"/programs/{pid}/test-cards", headers=ana, json={"card_number": "X", "title": "Y"}).status_code
        == 403
    )
    assert client.post(f"/programs/{pid}/fracas", headers=ana, json={"title": "Y"}).status_code == 403
    assert client.post("/hil/benches", headers=ana, json={"name": "B2"}).status_code == 403

    # Cross-org returns 404
    assert client.get(f"/test-cards/{card['id']}", headers=outsider).status_code == 404
    assert client.get(f"/fracas/{fr['id']}", headers=outsider).status_code == 404
    assert client.patch(f"/hil/benches/{bench['id']}", headers=outsider, json={"status": "offline"}).status_code == 404
    assert client.get(f"/programs/{pid}/calibrations", headers=outsider).status_code == 404
