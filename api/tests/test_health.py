"""Automatic run findings on real recordings: true problems found, no false alarms on healthy / parked data."""
import json

import numpy as np
from test_runs import REAL, _setup, stores  # noqa: F401

from app import health, parsers, worker


def _series(name, fmt):
    acc = {}
    for c in parsers.parse(str(REAL / name), fmt):
        ok = np.isfinite(c.v)
        t, v = c.t_ns[ok], c.v[ok]
        if c.name in acc:
            t, v = np.r_[acc[c.name][0], t], np.r_[acc[c.name][1], v]
        o = np.argsort(t, kind="stable")
        acc[c.name] = (t[o], v[o], c.unit)
    return acc


def _scan(name, fmt, history=()):
    events = parsers.metadata(str(REAL / name), fmt).get("events", [])
    return health.scan(_series(name, fmt), events, list(history))


def test_logged_error_is_a_critical_finding():
    f = _scan("sample.ulg", "ulog")["findings"]
    assert f[0]["severity"] == "critical" and "no barometer found" in f[0]["text"] and "(4x)" in f[0]["text"]


def test_failsafe_and_the_impact_behind_it():
    """Real PX4 hexa flight: PX4 logged a failsafe; gyro + accelerometer spike together at t~459.4 s."""
    f = _scan("px4_v6x_hexa_flight.ulg", "ulog")["findings"]
    assert any(x["kind"] == "event" and "Failsafe activated" in x["text"] for x in f)
    spikes = {x["channel"]: x["t"] for x in f if x["kind"] == "spikes"}
    assert 459.3 < spikes["sensor_combined.gyro_rad[0]"] < 459.6
    assert 459.3 < spikes["sensor_combined.accelerometer_m_s2[1]"] < 459.6
    frozen = [x for x in f if x["kind"] == "stuck" and len(x.get("channels", [])) > 1]
    assert frozen and "froze together" in frozen[0]["text"]  # 12 range-finder estimator channels = one finding


def test_no_false_alarms_on_clean_recordings():
    for name, fmt in [("seabird_sta0860.cnv", "cnv"), ("iss_nasa_jsc.oem", "oem"), ("ardusub_bench.tlog", "tlog"),
                      ("ch10_heim_gss100.c10", "ch10")]:
        assert _scan(name, fmt)["findings"] == [], name


def test_truck_at_rest_and_heading_wrap_are_not_findings():
    chans = {c.name: c for c in parsers.parse(str(REAL / "kenworth_t660_drive.log"), "candump",
                                              str(REAL / "j1939_demo.dbc"))}
    s = {n: (c.t_ns, c.v, c.unit) for n, c in chans.items()}
    assert health.scan(s, [], [])["findings"] == []
    f = _scan("ardupilot_vtol_pinpoint_f01.bin", "dataflash")["findings"]
    assert not [x for x in f if x["kind"] == "disagree" and "Yaw" in x["channel"]]  # 359 vs 1 deg is 2 apart


def test_chipped_blade_against_the_airframes_healthy_flights():
    """UAV-FD: same hexarotor, 4 healthy flights (fingerprints) vs the flight with a 10 % chipped blade on motor 4.
    Vibration is above every healthy flight; the healthy flights' own spread is the yardstick."""
    hist = list(json.loads((REAL / "uavfd_healthy_fingerprints.json").read_text()).values())
    s = _series("uavfd_fault_m4_10.mat", "mat")
    stats = {n: health.channel_stats(t, v) for n, (t, v, _) in s.items() if len(v) >= health.MIN_N}
    found = health.baseline(stats, hist, {})
    vibe = [x for x in found if x["channel"].startswith("VIBE.Vibe")]
    assert vibe and all("above every one of the 4 earlier runs" in x["text"] for x in vibe)
    assert any(x["channel"] == "VIBE.VibeX" for x in vibe)
    assert not [x for x in found if not health.HEALTH.search(x["channel"])]  # attitude/position never compared


def test_baseline_needs_two_earlier_runs():
    s = {"VIBE.VibeX": {"n": 100, "p05": 1, "p50": 5, "p95": 50, "noise": 1}}
    assert health.baseline(s, [s], {}) == []


def test_health_after_ingest_and_via_api(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead,
                      files={"file": ("sample.ulg", (REAL / "sample.ulg").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    h = client.get(f"/runs/{run['id']}/health", headers=lead).json()
    assert h["total"] >= 1 and "no barometer found" in h["findings"][0]["text"]
    assert h["channels"] > 200 and h["baseline_runs"] == []
    assert client.get(f"/runs/{run['id']}/health").status_code == 401
