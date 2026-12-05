"""Automatic run findings on real recordings: true problems found, no false alarms on healthy / parked data."""
import numpy as np
import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import health, learned, parsers, worker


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


@pytest.mark.parametrize("name,fmt", [("px4_v6x_hexa_flight.ulg", "ulog"), ("ardupilot_vtol_pinpoint_f01.bin",
                                                                            "dataflash")])
def test_findings_do_not_depend_on_channel_names(name, fmt):
    """Nothing is decided from a channel's name: the same real flight with every channel renamed to c0001, c0002...
    (values, times and units untouched) gives the same findings at the same times. A satellite, ship or rocket
    format with its own naming is judged exactly like a drone log."""
    s = _series(name, fmt)
    t0 = min(int(v[0][0]) for v in s.values() if len(v[0]))
    events = parsers.metadata(str(REAL / name), fmt).get("events", [])
    alias = {n: f"c{i:04d}" for i, n in enumerate(sorted(s))}
    real = health.scan(s, events, [], t0)["findings"]
    blind = health.scan({alias[n]: v for n, v in s.items()}, events, [], t0)["findings"]
    key = lambda f: (f["kind"], f["severity"], None if f["t"] is None else round(f["t"], 2),  # noqa: E731
                     sorted(alias.get(c, c) for c in f.get("channels") or [f["channel"]] if c))
    assert real and sorted(map(key, real), key=str) == sorted(map(key, blind), key=str)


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


def _uavfd():
    z = np.load(REAL / "uavfd_features.npz")
    names = sorted({k.split(".")[0] for k in z.files})
    return {n: ([str(c) for c in z[f"{n}.cols"]], z[f"{n}.X"]) for n in names}


def _flags(res):
    return [f for f in res["findings"] if f["severity"] != "info"]


def test_learned_normal_finds_chipped_blades_from_six_healthy_flights():
    """UAV-FD hexarotor: normal learned from its 6 healthy flights, no channel names given. A 10 % chipped blade on
    motor 2 / 5 / 6 shows as channels breaking their usual relationships together, vibration among them."""
    runs = _uavfd()
    healthy = [r for n, r in runs.items() if n.startswith("NO_FAULT")]
    for name in ("FAULT_M2_10", "FAULT_M5_10", "FAULT_M6_10"):
        top = _flags(learned.assess(healthy, runs[name]))
        assert top and top[0]["kind"] == "learned" and len(top[0]["channels"]) >= 2, name
        assert any(c.startswith("VIBE.") for f in top for c in f["channels"]), (name, top[0]["text"])
        assert "never seen in 6 earlier runs" in top[0]["text"] and top[0]["t"] is not None
    m2 = _flags(learned.assess(healthy, runs["FAULT_M2_10"]))[0]
    assert m2["severity"] == "critical" and "VIBE.VibeY" in m2["text"] and m2["t"] == 0  # chipped from take-off


def test_learned_normal_on_held_out_healthy_flights():
    """Each healthy flight judged against the other five (what the product sees). Measured: 3-6 quiet; NO_FAULT1
    (flown at another site: longitude) and NO_FAULT2 (battery voltage step on all six ESCs at t~132 s) carry real
    novelty for a 5-flight history - each one click from 'mark as normal'. Pinned so it cannot get worse."""
    runs = {n: r for n, r in _uavfd().items() if n.startswith("NO_FAULT")}
    loud = {n for n, r in runs.items() if _flags(learned.assess([x for m, x in runs.items() if m != n], r))}
    assert loud <= {"NO_FAULT1", "NO_FAULT2"}, loud


def test_finding_names_the_channel_that_broke_first():
    runs = _uavfd()
    top = _flags(learned.assess([r for n, r in runs.items() if n.startswith("NO_FAULT")], runs["FAULT_M2_10"]))[0]
    # every channel's evidence starts at take-off (the CUSUM change point): the blade was chipped before the flight
    assert "first to break: " in top["text"] and "(t=0 s), then" in top["text"], top["text"]
    assert "than its partners predict" in top["text"] and "p=" in top["text"]


def test_recurring_break_is_known_behaviour_not_a_new_fault():
    """The chipped-blade break, seen in 2 of the last runs, is downgraded to 'recurring' (ESA's daily events);
    once only, or on other channels, it stays a fault."""
    runs = _uavfd()
    healthy = [r for n, r in runs.items() if n.startswith("NO_FAULT")]
    fresh = lambda: learned.assess(healthy, runs["FAULT_M6_10"])["findings"]  # noqa: E731
    sig = learned.signature(fresh())
    assert _flags({"findings": learned.mark_recurring(fresh(), [sig, []])})  # seen once: still a fault
    assert _flags({"findings": learned.mark_recurring(fresh(), [[({"other.x"}, 1e9)], [({"other.y"}, 1e9)]])})
    small = [[(s, size / 5) for s, size in sig]] * 2  # same channels, but they broke 5x softer before
    assert _flags({"findings": learned.mark_recurring(fresh(), small)})
    done = learned.mark_recurring(fresh(), [sig, [], sig])
    assert not _flags({"findings": done})
    f = next(x for x in done if x.get("recurring"))
    assert f["recurring"] == 2 and f["text"].startswith("recurring, seen in 2 of the last 3 runs")
    assert learned.signature(done)  # still counts toward the next run's recurrence


def test_features_from_raw_flight():
    s = _series("uavfd_fault_m4_10.mat", "mat")
    cols, X = learned.features(s, min(int(t[0]) for t, _, _ in s.values() if len(t)))
    ref = _uavfd()["NO_FAULT2"][0]
    # same airframe: every value feature lines up with history. Message rates (|n) are grouped by shared timestamps,
    # not names, so two messages logged at the same instants in one flight share one rate there
    vals = {c for c in cols if not c.endswith("|n")}
    assert vals <= set(ref) and X.shape[1] == len(cols)
    rates = {c for c in cols if c.endswith("|n")}
    assert len(rates & set(ref)) >= 0.8 * len(rates)
    assert any("~" in c and c.endswith("Hz") for c in cols)  # spectrum bands of the fast IMU channels
    assert learned.from_bytes(learned.to_bytes((cols, X)))[1].shape == X.shape


def test_learned_normal_needs_three_earlier_runs():
    runs = list(_uavfd().values())
    assert learned.assess(runs[:2], runs[2]) == {"findings": [], "learned": {"history": 2, "needs": 3}}


def test_health_after_ingest_and_via_api(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead,
                      files={"file": ("sample.ulg", (REAL / "sample.ulg").read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    h = client.get(f"/runs/{run['id']}/health", headers=lead).json()
    assert h["total"] >= 1 and "no barometer found" in h["findings"][0]["text"]
    assert h["channels"] > 200 and h["baseline_runs"] == []
    r = client.get(f"/runs/{run['id']}", headers=lead).json()  # finding times = the run's own clock
    ev = next(e for e in r["events"] if "no barometer found" in e["text"])
    assert h["findings"][0]["t"] == pytest.approx(ev["t"], abs=1e-6)
    assert client.get(f"/runs/{run['id']}/health").status_code == 401
    assert h["learned"] == {"history": 0, "needs": 3, "flagged": False}  # first run of this program: nothing learned
    ok = client.post(f"/runs/{run['id']}/health/normal", headers=lead).json()
    assert ok["learned"]["accepted_by"]
    analyst = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert client.post(f"/runs/{run['id']}/health/normal", headers=analyst).status_code == 403


def test_impact_after_failsafe_is_one_incident():
    """PX4 hexa: 28 channels misbehave within 2 s at t~459 s, 18.6 s after the logged failsafe -> one incident."""
    f = _scan("px4_v6x_hexa_flight.ulg", "ulog")["findings"]
    inc = [x for x in f if x["kind"] == "incident" and 458.5 < x["t"] < 460]
    assert inc and inc[0]["severity"] == "critical"
    assert "after logged \"[failsafe] Failsafe activated\"" in inc[0]["text"]
    assert len(inc[0]["channels"]) >= 20


def test_live_scoring_flags_the_fault_seconds_as_they_arrive():
    """Live mode: the normal is prepared once, then each new block is scored. The 10 % chipped-blade flight (motor 5)
    is flagged within its first minute, dated to take-off; a held-out healthy flight stays silent throughout."""
    runs = _uavfd()
    healthy = {n: r for n, r in runs.items() if n.startswith("NO_FAULT")}
    prep = learned.prepare(list(healthy.values()))
    cols, X = runs["FAULT_M5_10"]
    secs = learned.live_seconds(prep, (cols, X[:60]))  # only the first minute has arrived
    assert secs and secs[0]["t"] == 0 and len(secs[0]["channels"]) >= 2
    quiet = learned.prepare([r for n, r in healthy.items() if n != "NO_FAULT5"])
    assert learned.live_seconds(quiet, healthy["NO_FAULT5"]) == []


def test_wear_trend_on_a_real_degrading_airframe():
    """Same hexarotor flown healthy, then with a 5 % and a 10 % chipped blade on motor 6: vibration drifts away from
    its learned healthy self run after run. An all-healthy sequence shows no trend."""
    from app import insights

    u = _uavfd()
    wear = insights.trend_of([u[n] for n in ("NO_FAULT2", "NO_FAULT3", "NO_FAULT4", "NO_FAULT5", "NO_FAULT6",
                                             "FAULT_M6_5", "FAULT_M6_10")])
    # vibration drifts most; the magnetometer (XKF2.MZ, disturbed by motor current) drifts along with it
    assert wear and wear[0]["channel"] == "VIBE.VibeX" and wear[0]["latest_x_normal"] > 1 and len(wear) <= 2, wear
    assert insights.trend_of([u[f"NO_FAULT{k}"] for k in range(1, 7)]) == []
