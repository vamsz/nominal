"""Import pipeline on real files: format from first bytes (wrong / missing extensions), asset from the hardware ID
inside the file (real Pixhawk sys_uuid), and the cross-program import queue with failed checks."""

from test_runs import REAL, _setup, stores  # noqa: F401

from app import parsers, worker

HEXA_UUID = "00060000000038383431353351040022003e"  # logged by the real Pixhawk 6X in px4_v6x_hexa_flight.ulg


def head(name: str) -> bytes:
    return (REAL / name).read_bytes()[:4096]


def test_format_from_first_bytes_with_wrong_or_missing_extension():
    assert parsers.detect("flight_412", head("sample.ulg")) == "ulog"  # ULog magic
    assert parsers.detect("telemetry.dat", head("ardusub_bench.tlog")) == "tlog"  # µs stamp + MAVLink 2 0xFD
    assert parsers.detect("boat.dat", head("nmea_humminbird_m37.nmea")) == "nmea"
    assert parsers.detect("export.dat", head("sample_imu.csv")) == "csv"
    assert parsers.detect("truck.log", head("kenworth_t660_drive.log")) == "candump"
    assert parsers.detect("truck.txt", head("kenworth_t660_drive.log")) is None  # candump text, but no .log: unknown
    assert parsers.detect("notes.dat", b"\x89PNG\r\n\x1a\n") is None


def test_upload_without_extension_and_asset_detected_from_hardware_id(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    asset = client.post("/assets", headers=lead,
                        json={"name": "HX-6 #1", "kind": "vehicle", "serial": HEXA_UUID.upper()}).json()
    r = client.post(f"/programs/{pid}/runs", headers=lead,
                    files={"file": ("flight_412", (REAL / "px4_v6x_hexa_flight.ulg").read_bytes())})
    assert r.status_code == 201 and r.json()["format"] == "ulog"
    worker.ingest(stores.queued[-1])
    run = client.get(f"/runs/{r.json()['id']}", headers=lead).json()
    assert run["status"] == "ready" and run["asset_id"] == asset["id"]  # serial matched case-insensitively

    other = client.post(f"/programs/{pid}/runs", headers=lead,
                        files={"file": ("v4pro.ulg", (REAL / "sample_appended_multiple.ulg").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    assert client.get(f"/runs/{other['id']}", headers=lead).json()["asset_id"] is None  # different board: no guess

    q = {x["id"]: x for x in client.get("/runs/recent", headers=lead).json()}
    assert q[run["id"]]["asset_name"] == "HX-6 #1"
    assert q[run["id"]]["asset_detected"] == {"by": "sys_uuid", "value": HEXA_UUID, "asset": "HX-6 #1"}


def test_import_queue_reports_failed_checks_and_stays_in_org(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Yard"}).json()
    client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={"scope": "program", 
        "code": "TP-SPD", "title": "Yard speed", "limits": [{"channel": "CCVS1.WheelBasedVehicleSpeed", "kind": "max",
                                                           "hi": 50}]})
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    q = client.get("/runs/recent", headers=lead).json()
    mine = next(x for x in q if x["id"] == run["id"])
    assert (mine["checks_failed"], mine["checks_total"], mine["program_name"]) == (1, 1, "UAS")  # real overspeed
    outsider = as_user(org + "-x", "admin", "org_admin")
    assert all(x["id"] != run["id"] for x in client.get("/runs/recent", headers=outsider).json())


def test_home_today_alerts_and_program_health(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    plan = client.post(f"/programs/{pid}/test-plans", headers=lead, json={"name": "Yard"}).json()
    for code, hi in (("TP-SPD", 50), ("TP-RPM", 2100)):
        ch = "CCVS1.WheelBasedVehicleSpeed" if code == "TP-SPD" else "EEC1.EngineSpeed"
        client.post(f"/test-plans/{plan['id']}/test-points", headers=lead, json={"scope": "program", 
            "code": code, "title": code, "limits": [{"channel": ch, "kind": "max", "hi": hi}]})
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()),
        "dbc": ("j1939.dbc", (REAL / "j1939_demo.dbc").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    points = client.get(f"/test-plans/{plan['id']}", headers=lead).json()["points"]
    tp = next(p for p in points if p["code"] == "TP-RPM")
    client.post(f"/test-points/{tp['id']}/close", json={"run_id": run["id"], "note": "1791 rpm < 2100"}, headers=lead)

    h = client.get("/home", headers=lead).json()
    assert h["today"]["runs"] == 1 and h["today"]["checks_failed"] == 1  # the real overspeed
    assert h["alerts"][0]["level"] == "fail" and "TP-SPD" in h["alerts"][0]["text"]
    (ph,) = h["health"]
    assert (ph["points"], ph["closed"], ph["next"]) == (2, 1, "TP-SPD TP-SPD")
