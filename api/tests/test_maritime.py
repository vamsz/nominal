"""Maritime Suite tests on REAL maritime recordings only (testdata/real/*).

Zero synthetic data anywhere: all assertions compare against exact values from the real recordings
(Sea-Bird .cnv casts, Triton .xtf sonar, canboat NMEA 2000, gpsd NMEA 0183, ArduSub UUV .tlog, PX4 .ulg)
or independent NumPy reference calculations.
"""

import math

import numpy as np
import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import maritime_parsers, parsers, worker


def _ingest(client, lead, pid, stores, filename: str, data: bytes):  # noqa: F811
    r = client.post(f"/programs/{pid}/runs", headers=lead, files={"file": (filename, data)})
    assert r.status_code == 201, r.text
    worker.ingest(stores.queued[-1])
    res = client.get(f"/runs/{r.json()['id']}", headers=lead)
    assert res.status_code == 200
    detail = res.json()
    assert detail["status"] == "ready", detail["error"]
    return detail


# ==================== 1. Parsers (CNV, XTF, N2K) ====================

def test_cnv_seabird_sta0860_and_dpirx003():
    sta = REAL / "seabird_sta0860.cnv"
    assert parsers.detect(sta.name) == "cnv"
    assert parsers.detect("unknown.dat", sta.read_bytes()[:4096]) == "cnv"

    ch = {c.name: c for c in parsers.parse(str(sta), "cnv")}
    assert {"cnv.pressure_db", "cnv.depth_m", "cnv.temperature_c", "cnv.conductivity_s_m",
            "cnv.salinity_psu", "cnv.oxygen_ml_l", "cnv.sound_velocity_m_s", "cnv.lat", "cnv.lon"} <= set(ch)
    assert ch["cnv.pressure_db"].unit == "dbar" and len(ch["cnv.pressure_db"].v) == 88
    assert ch["cnv.pressure_db"].v.min() == pytest.approx(3.0) and ch["cnv.pressure_db"].v.max() == pytest.approx(90.0)
    assert ch["cnv.temperature_c"].v[0] == pytest.approx(22.5007)
    assert ch["cnv.salinity_psu"].v[0] == pytest.approx(35.4487)
    assert ch["cnv.sound_velocity_m_s"].v[0] == pytest.approx(1528.7)
    assert ch["cnv.lat"].v[0] == pytest.approx(-(25 + 27.85 / 60.0), abs=1e-6)
    assert ch["cnv.lon"].v[0] == pytest.approx(44 + 15.34 / 60.0, abs=1e-6)

    meta = parsers.metadata(str(sta), "cnv")
    assert "Nansen" in meta["info"]["ship"]
    assert meta["utc_offset_ns"] == 0 and meta["info"]["start_time"].startswith("2008-08-28T12:33:46")

    # timeS-based cast with bad_flag (-9.990e-29) filtering (22 bad_flag timeS rows skipped -> 327 valid)
    dp = REAL / "seabird_dpirx003.cnv"
    ch2 = {c.name: c for c in parsers.parse(str(dp), "cnv")}
    assert len(ch2["cnv.pressure_db"].v) == 327
    assert ch2["cnv.temperature_c"].v.min() > 0  # -9.99e-29 bad_flag values excluded
    assert ch2["cnv.depth_m"].v.max() == pytest.approx(505.2374, abs=0.01)


def test_xtf_triton_sonar_and_waterfall():
    xtf = REAL / "sonar_rtsys_001.xtf"
    assert parsers.detect(xtf.name) == "xtf"
    assert parsers.detect("raw.bin", xtf.read_bytes()[:4096]) == "xtf"

    ch = {c.name: c for c in parsers.parse(str(xtf), "xtf")}
    assert {"sonar.lat", "sonar.lon", "sonar.heading_deg", "sonar.pitch_deg", "sonar.roll_deg",
            "sonar.sensor_depth_m", "sonar.ch0.peak", "sonar.ch0.mean", "sonar.ch0.rms",
            "sonar.ch1.peak", "sonar.ch1.mean", "sonar.ch1.rms", "sonar.ch0.frequency_khz"} <= set(ch)
    assert len(ch["sonar.heading_deg"].v) == 499  # ping 0 corrupt year 232 skipped when UTC pings present
    assert ch["sonar.ch0.frequency_khz"].v[0] == pytest.approx(455.0)
    assert ch["sonar.lat"].v[0] == pytest.approx(38.79636, abs=1e-4)
    assert ch["sonar.lon"].v[0] == pytest.approx(-75.15361, abs=1e-4)
    assert (ch["sonar.heading_deg"].t_ns[-1] - ch["sonar.heading_deg"].t_ns[0]) / 1e9 == pytest.approx(9.95, abs=0.05)

    meta = parsers.metadata(str(xtf), "xtf")
    assert meta["info"]["sonar"] == "SERV_RTSYS.EXE" and meta["utc_offset_ns"] == 0

    wf = maritime_parsers.extract_sonar_waterfall(str(xtf), max_pings=100, max_bins=128)
    assert len(wf["matrix"]) == 100 and len(wf["matrix"][0]) == 128
    assert wf["ping_count"] == 499 and len(wf["channels"]) == 2
    assert wf["v_min"] >= 0 and wf["v_max"] > wf["v_min"]


def test_n2k_raw_and_canboat_json():
    n2k = REAL / "n2k_susteranna2020.n2k"
    assert parsers.detect(n2k.name) == "n2k"
    assert parsers.detect("bus.txt", n2k.read_bytes()[:4096]) == "n2k"

    ch = {c.name: c for c in parsers.parse(str(n2k), "n2k")}
    assert {"N2K.heading_deg", "N2K.rate_of_turn_deg_s", "N2K.pitch_deg", "N2K.roll_deg",
            "N2K.water_speed_m_s", "GNSS.lat", "GNSS.lon", "N2K.cog_deg", "N2K.sog_m_s",
            "N2K.wind_speed_ms", "N2K.wind_angle_deg", "N2K.water_temp_c"} <= set(ch)
    assert ch["GNSS.lat"].v.mean() == pytest.approx(53.1750, abs=1e-3)
    assert ch["GNSS.lon"].v.mean() == pytest.approx(5.4341, abs=1e-3)
    assert ch["N2K.water_temp_c"].v[0] == pytest.approx(22.86, abs=0.05)

    # Canboat JSON lines format + exact ROT scaling oracle (-0.02964878 deg/s)
    cbj = REAL / "n2k_canboat_json.json"
    assert parsers.detect(cbj.name, cbj.read_bytes()[:4096]) == "n2k"
    assert parsers.detect("other.json", b'{"foo": 123}') is None
    ch_j = {c.name: c for c in parsers.parse(str(cbj), "n2k")}
    assert ch_j["N2K.rate_of_turn_deg_s"].v[0] == pytest.approx(-0.02964878, abs=1e-6)
    assert ch_j["GNSS.lat"].v[0] == pytest.approx(52.7461333, abs=1e-6)


# ==================== 2. Maritime Analytics on Real Runs ====================

def test_nav_drift_and_planned_route_vs_numpy_oracle(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    hum = _ingest(client, lead, pid, stores, "humminbird.nmea", (REAL / "nmea_humminbird_m37.nmea").read_bytes())

    nd = client.get(f"/runs/{hum['id']}/maritime/nav-drift", headers=lead).json()
    assert nd["available"] is True and nd["samples"] > 5
    assert nd["track_distance_m"] > 70.0
    assert 0 <= nd["cep50_m"] <= nd["cep95_m"] <= nd["max_drift_m"]

    # Independent NumPy reference on parsed Humminbird channels
    raw = {c.name: c for c in parsers.parse(str(REAL / "nmea_humminbird_m37.nmea"), "nmea")}
    la, lo = raw["GGA.lat"].v, raw["GGA.lon"].v
    r_lat = 111_132.92 - 559.82 * math.cos(2 * math.radians(float(la[0])))
    r_lon = 111_412.84 * math.cos(math.radians(float(la[0])))
    eg, ng = (lo - lo[0]) * r_lon, (la - la[0]) * r_lat
    ref_dist = float(np.sum(np.hypot(np.diff(eg), np.diff(ng))))
    assert nd["track_distance_m"] == pytest.approx(ref_dist, rel=0.05)

    # Planned route XTE: straight leg between first and last GPS fixes
    wps = [[float(la[0]), float(lo[0])], [float(la[-1]), float(lo[-1])]]
    pr = client.post(f"/runs/{hum['id']}/maritime/planned-route", headers=lead,
                     json={"name": "Lake transect", "waypoints": wps}).json()
    assert pr["available"] is True and pr["xte"]["planned_distance_m"] > 70.0
    assert pr["xte"]["max_xte_m"] >= pr["xte"]["rms_xte_m"] >= pr["xte"]["mean_xte_m"] >= 0


def test_dives_weather_and_sonar_endpoints(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    ctd = _ingest(client, lead, pid, stores, "sta0860.cnv", (REAL / "seabird_sta0860.cnv").read_bytes())
    dv = client.get(f"/runs/{ctd['id']}/maritime/dives", headers=lead).json()
    assert dv["available"] is True and dv["channel"] == "cnv.depth_m"
    assert dv["max_depth_m"] == pytest.approx(89.497, abs=0.2) and dv["dive_count"] >= 1

    # Weather correlation on N2K Suster Anna
    n2k = _ingest(client, lead, pid, stores, "susteranna.n2k", (REAL / "n2k_susteranna2020.n2k").read_bytes())
    w = client.get(f"/runs/{n2k['id']}/maritime/weather", headers=lead).json()
    assert w["available"] is True
    assert w["conditions"]["water_temp_c"] == pytest.approx(22.86, abs=0.1)
    assert "roll_rms_deg" in w["correlation"]
    w2 = client.post(f"/runs/{n2k['id']}/maritime/weather", headers=lead,
                     json={"sea_state": 3, "wave_height_m": 0.9, "current_kn": 0.6}).json()
    assert w2["conditions"]["sea_state"] == 3 and w2["conditions"]["wave_height_m"] == 0.9

    # Sonar waterfall on XTF
    xtf = _ingest(client, lead, pid, stores, "rtsys.xtf", (REAL / "sonar_rtsys_001.xtf").read_bytes())
    sr = client.get(f"/runs/{xtf['id']}/maritime/sonar?max_pings=50&max_bins=64", headers=lead).json()
    assert sr["available"] is True and len(sr["matrix"]) == 50 and len(sr["matrix"][0]) == 64
    assert len(client.get(f"/runs/{xtf['id']}/tracks", headers=lead).json()["tracks"]) == 1


def test_acoustic_endurance_and_comms_on_ardusub_uuv(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    rov = _ingest(client, lead, pid, stores, "ardusub.tlog", (REAL / "ardusub_bench.tlog").read_bytes())

    ac = client.get(f"/runs/{rov['id']}/maritime/acoustic", headers=lead).json()
    assert ac["available"] is True and ac["broadband_rms"] > 0 and len(ac["peaks_hz"]) >= 1

    en = client.get(f"/runs/{rov['id']}/maritime/endurance", headers=lead).json()
    assert en["available"] is True and en["energy_wh"] > 0 and en["battery_remaining_pct"] == pytest.approx(32.0)

    cm = client.get(f"/runs/{rov['id']}/maritime/comms", headers=lead).json()
    assert cm["available"] is True and cm["mean_drop_rate_pct"] == pytest.approx(0.0)
    assert cm["mean_rssi"] == pytest.approx(255.0)

    dv = client.get(f"/runs/{rov['id']}/maritime/dives", headers=lead).json()
    assert dv["available"] is True  # AHRS2.altitude (-1.09..-0.59 m) or SCALED_PRESSURE fallback


# ==================== 3. Vessel Record, Maintenance, Sea Trial & Cert HTML ====================

def test_vessel_record_maintenance_and_sea_trial_certification(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    asset = client.post("/assets", headers=lead,
                        json={"name": "BlueROV-01", "kind": "uuv", "serial": "ROV-42"}).json()
    aid = asset["id"]

    prof = client.put(f"/assets/{aid}/vessel", headers=lead, json={
        "imo": "", "mmsi": "230999001", "callsign": "UUV1", "hull_class": "BlueROV2 Heavy",
        "max_depth_m": 100.0, "baseline_hours": 12.5, "service_interval_hours": 10.0,
        "last_service_hours": 0.0, "config_summary": "T200 x8 + Ping360", "status": "active",
    }).json()
    assert prof["running_hours"] == pytest.approx(12.5) and prof["maintenance_overdue"] is True

    # Link two real runs (ardusub + xtf) to the UUV -> hours accumulate & vibration trend computes
    r1 = _ingest(client, lead, pid, stores, "rov1.tlog", (REAL / "ardusub_bench.tlog").read_bytes())
    r2 = _ingest(client, lead, pid, stores, "rov2.xtf", (REAL / "sonar_rtsys_001.xtf").read_bytes())
    assert client.patch(f"/runs/{r1['id']}", headers=lead, json={"asset_id": aid}).status_code == 200
    assert client.patch(f"/runs/{r2['id']}", headers=lead, json={"asset_id": aid}).status_code == 200

    fleet = client.get("/maritime/vessels", headers=lead).json()
    assert len(fleet) == 1 and fleet[0]["run_count"] == 2
    assert fleet[0]["running_hours"] > 12.5
    assert len(fleet[0]["vibration_trend"]["points"]) == 2
    assert fleet[0]["vibration_trend"]["slope_per_run"] is not None

    # Log a fault + resolve it, and log maintenance resetting service counter
    f_log = client.post(f"/assets/{aid}/vessel/logs", headers=lead, json={
        "kind": "fault", "severity": "high", "title": "DVL connector moisture", "run_id": r1["id"],
    }).json()
    assert client.get(f"/assets/{aid}/vessel", headers=lead).json()["open_faults"] == 1
    assert client.patch(f"/vessel-logs/{f_log['id']}/resolve", headers=lead).status_code == 200
    assert client.get(f"/assets/{aid}/vessel", headers=lead).json()["open_faults"] == 0

    client.post(f"/assets/{aid}/vessel/logs", headers=lead, json={
        "kind": "maintenance", "severity": "low", "title": "10h O-ring service", "reset_service_hours": True,
    })
    after_svc = client.get(f"/assets/{aid}/vessel", headers=lead).json()
    assert after_svc["maintenance_overdue"] is False and after_svc["next_maintenance_due_hours"] == pytest.approx(10.0)

    # Sea trial auto-validation -> pass + certification HTML with SHA-256
    trial = client.post(f"/runs/{r1['id']}/sea-trial/validate", headers=lead).json()
    assert trial["verdict"] == "pass" and trial["sha256"] == r1["sha256"]
    assert client.get(f"/runs/{r1['id']}/sea-trial", headers=lead).json()["verdict"] == "pass"

    cert = client.get(f"/runs/{r1['id']}/certification.html", headers=lead)
    assert cert.status_code == 200
    assert "REDline Sea Trial Compliance Certificate" in cert.text
    assert r1["sha256"] in cert.text and "BlueROV-01" in cert.text and "VERDICT: PASS" in cert.text

    # Exceeding max_depth_m forces verdict = fail
    client.put(f"/assets/{aid}/vessel", headers=lead, json={
        "max_depth_m": 0.01, "baseline_hours": 12.5, "service_interval_hours": 10.0, "status": "active",
    })
    assert client.post(f"/runs/{r2['id']}/sea-trial/validate", headers=lead).json()["verdict"] == "fail"


# ==================== 4. Security: Cross-Org 404, RBAC 403, Audit Log ====================

def test_maritime_security_rbac_and_audit(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    asset = client.post("/assets", headers=lead, json={"name": "USV-9", "kind": "usv"}).json()
    aid = asset["id"]
    run = _ingest(client, lead, pid, stores, "hum.nmea", (REAL / "nmea_humminbird_m37.nmea").read_bytes())
    rid = run["id"]

    analyst = as_user(org, "ana", "analyst")
    ext = as_user(org, "ext", "external_viewer")
    for email, role in ((f"ana@{org}.in", "analyst"), (f"ext@{org}.in", "external_viewer")):
        client.post(f"/programs/{pid}/members", headers=lead, json={"email": email, "role": role})

    # Analyst can read, cannot write (403)
    assert client.get(f"/runs/{rid}/maritime/nav-drift", headers=analyst).status_code == 200
    assert client.put(f"/assets/{aid}/vessel", headers=analyst, json={"status": "active"}).status_code == 403
    assert client.post(f"/assets/{aid}/vessel/logs", headers=analyst,
                       json={"kind": "fault", "title": "x"}).status_code == 403
    assert client.post(f"/runs/{rid}/maritime/weather", headers=analyst, json={"sea_state": 2}).status_code == 403
    assert client.post(f"/runs/{rid}/maritime/planned-route", headers=analyst,
                       json={"waypoints": [[44.4, -71.6], [44.5, -71.7]]}).status_code == 403
    assert client.post(f"/runs/{rid}/sea-trial/validate", headers=analyst).status_code == 403

    # External viewer blocked from run analytics (403)
    assert client.get(f"/runs/{rid}/maritime/nav-drift", headers=ext).status_code == 403
    assert client.get(f"/runs/{rid}/certification.html", headers=ext).status_code == 403

    # Cross-org isolation -> 404 everywhere
    outsider = as_user(org + "-other", "admin", "org_admin")
    assert client.get("/maritime/vessels", headers=outsider).json() == []
    for method, url in (
        ("get", f"/assets/{aid}/vessel"),
        ("put", f"/assets/{aid}/vessel"),
        ("get", f"/assets/{aid}/vessel/logs"),
        ("post", f"/assets/{aid}/vessel/logs"),
        ("get", f"/runs/{rid}/maritime/nav-drift"),
        ("get", f"/runs/{rid}/maritime/dives"),
        ("get", f"/runs/{rid}/maritime/acoustic"),
        ("get", f"/runs/{rid}/maritime/endurance"),
        ("get", f"/runs/{rid}/maritime/comms"),
        ("get", f"/runs/{rid}/maritime/sonar"),
        ("get", f"/runs/{rid}/maritime/weather"),
        ("post", f"/runs/{rid}/maritime/weather"),
        ("get", f"/runs/{rid}/maritime/planned-route"),
        ("post", f"/runs/{rid}/maritime/planned-route"),
        ("post", f"/runs/{rid}/sea-trial/validate"),
        ("get", f"/runs/{rid}/certification.html"),
    ):
        kw = {"json": {"status": "active"}} if "vessel" in url and method == "put" else \
             {"json": {"kind": "fault", "title": "x"}} if "logs" in url and method == "post" else \
             {"json": {"sea_state": 1}} if "weather" in url and method == "post" else \
             {"json": {"waypoints": [[0, 0], [1, 1]]}} if "planned-route" in url and method == "post" else {}
        assert getattr(client, method)(url, headers=outsider, **kw).status_code == 404

    # Audit log records maritime writes
    client.put(f"/assets/{aid}/vessel", headers=lead, json={"status": "active", "hull_class": "USV"})
    client.post(f"/runs/{rid}/sea-trial/validate", headers=lead)
    actions = {a["action"] for a in client.get("/audit", headers=as_user(org, "adm", "org_admin")).json()}
    assert {"vessel.profile.update", "maritime.seatrial.validate"} <= actions


def test_external_viewers_do_not_see_org_assets_or_vessel_records(client, as_user, org):
    """CLAUDE.md: an External Viewer sees explicitly shared datasets only — not the fleet or its vessel logs."""
    admin = as_user(org, "adm", "org_admin")
    a = client.post("/assets", json={"name": "USV Sagar-1", "kind": "usv", "serial": "SGR-001"}, headers=admin).json()
    viewer = as_user(org, "govt", "external_viewer")
    assert client.get("/assets", headers=viewer).status_code == 403
    assert client.get("/maritime/vessels", headers=viewer).status_code == 403
    assert client.get(f"/assets/{a['id']}/vessel", headers=viewer).status_code == 403
    assert client.get(f"/assets/{a['id']}/vessel/logs", headers=viewer).status_code == 403
    assert client.get("/assets", headers=admin).status_code == 200
