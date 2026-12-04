"""Map tracks from real recordings: PX4 Pixhawk 6X hexa flight (Hangzhou), ArduSub on the bench (no GPS fix),
and a real OpenSky ADS-B snapshot over Bengaluru streamed through a live feed."""

import json

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import live, liveagent, tracks, worker


def _ingest(client, lead, pid, stores, name):  # noqa: F811
    run = client.post(f"/programs/{pid}/runs", files={"file": (name, (REAL / name).read_bytes())}, headers=lead).json()
    worker.ingest(stores.queued[-1])
    return run["id"]


def test_px4_flight_track(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    rid = _ingest(client, lead, pid, stores, "px4_v6x_hexa_flight.ulg")
    res = client.get(f"/runs/{rid}/tracks", headers=lead).json()
    (tr,) = res["tracks"]  # one vehicle track: fused estimate preferred over raw GPS / estimator instances
    assert tr["kind"] == "vehicle" and tr["source"] == "vehicle_global_position" and len(tr["t"]) == 468
    assert 30.151236 < min(tr["lat"]) < max(tr["lat"]) < 30.151462  # the real flight, near Hangzhou
    assert 120.191367 < min(tr["lon"]) < max(tr["lon"]) < 120.191733
    assert max(tr["alt"]) == pytest.approx(20.24, abs=0.01)  # climbed to ~20 m
    run = client.get(f"/runs/{rid}", headers=lead).json()
    assert 0 <= tr["t"][0] < tr["t"][-1] <= run["duration_s"]

    short = client.get(f"/runs/{rid}/tracks?max_points=50", headers=lead).json()["tracks"][0]
    assert len(short["t"]) <= 50 and short["t"][-1] == tr["t"][-1]
    last10 = client.get(f"/runs/{rid}/tracks?window_s=10", headers=lead).json()["tracks"][0]
    assert last10["t"][0] >= run["duration_s"] - 10.01


def test_no_fix_means_no_track(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    rid = _ingest(client, lead, pid, stores, "ardusub_bench.tlog")  # GLOBAL_POSITION_INT present but all zeros
    assert client.get(f"/runs/{rid}/tracks", headers=lead).json()["tracks"] == []


def test_pre_fix_positions_near_zero_are_not_on_the_map(client, as_user, org, stores):  # noqa: F811
    """Real ArduPlane tlog: before GPS lock, GLOBAL_POSITION_INT reads a few metres off 0,0 (lat -0.00003); the map
    must not draw the flight from the Gulf of Guinea to Greece (found relaying this flight through Mission Planner)."""
    lead, pid = _setup(client, as_user, org)
    rid = _ingest(client, lead, pid, stores, "ardupilot_plane_20170710.tlog")
    tr = next(t for t in client.get(f"/runs/{rid}/tracks", headers=lead).json()["tracks"] if t["kind"] == "vehicle")
    assert 38.47 < min(tr["lat"]) and max(tr["lat"]) < 38.49 and 23.15 < min(tr["lon"]) and max(tr["lon"]) < 23.17


def test_adsb_live_feed_tracks_every_aircraft(client, as_user, org, stores, monkeypatch):  # noqa: F811
    monkeypatch.setattr(live, "publish", lambda *a: None)
    doc = json.loads((REAL / "opensky_bengaluru.json").read_text())
    seen: dict[str, int] = {}
    samples = liveagent.opensky_samples(doc, seen)
    assert liveagent.opensky_samples(doc, seen) == []  # same snapshot again: nothing new
    lead, pid = _setup(client, as_user, org)
    feed = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "BLR air picture"}, headers=lead)
    rid = feed.json()["id"]
    points = [{"t_ns": t, "values": {name: v}} for name, _, t, v in samples]
    assert client.post(f"/live/{rid}/write", json=points, headers=lead).status_code == 200

    res = client.get(f"/runs/{rid}/tracks", headers=lead).json()
    with_pos = {(s[1] or "").strip() or s[0]: s for s in doc["states"] if s[5] is not None and s[6] is not None}
    assert {t["name"] for t in res["tracks"]} == set(with_pos) and all(t["kind"] == "aircraft" for t in res["tracks"])
    akasa = next(t for t in res["tracks"] if t["name"] == "AKJ645Y")  # descending into BLR
    assert (akasa["lat"][0], akasa["lon"][0]) == (13.1902, 77.6263) and akasa["alt"][0] == pytest.approx(1203.96)


def test_receiver_feed_aircraft_named_by_callsign(client, as_user, org, stores, monkeypatch):  # noqa: F811
    """readsb's real SBS output keys aircraft by ICAO; the map shows the MSG,1 callsign once it was heard."""
    monkeypatch.setattr(live, "publish", lambda *a: None)
    lines = (REAL / "adsb_readsb_delft.sbs").read_text().splitlines()
    lead, pid = _setup(client, as_user, org)
    rid = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "range ADS-B"}, headers=lead).json()["id"]
    pts = [{"t_ns": 10**18 + i, "values": {n: v}} for i, ln in enumerate(lines) for n, _, _, v in
           liveagent.sbs_samples(ln, 0)]
    assert client.post(f"/live/{rid}/write", json=pts, headers=lead).status_code == 200
    (tr,) = client.get(f"/runs/{rid}/tracks", headers=lead).json()["tracks"]
    assert tr["name"] == "406B90"  # no identity heard yet
    import uuid
    liveagent._save_meta(uuid.UUID(rid), "aircraft", {"406B90": {"callsign": "EZY85MH"}})
    (tr,) = client.get(f"/runs/{rid}/tracks", headers=lead).json()["tracks"]
    assert tr["name"] == "EZY85MH (406B90)" and tr["kind"] == "aircraft"


def test_reference_points_are_not_tracks():
    """Real ArduPilot logs carry lat/lon that are not the vehicle: mission items (CMD), terrain lookups (TERR /
    TERRAIN_REPORT), EKF origins (ORGN, ORGN[1]) and home (HOME_POSITION). Only the vehicle goes on the map."""
    from app import parsers

    for f, kind, want in [("ardupilot_vtol_pinpoint_f01.bin", "dataflash", ["POS", "AHR2", "GPS"]),
                          ("ardupilot_plane_20170710.tlog", "tlog", ["GLOBAL_POSITION_INT", "GPS_RAW_INT"])]:
        names = [c.name for c in parsers.parse(str(REAL / f), kind)]
        assert [g[0] for g in tracks.find_sources(names)] == want, f


def test_find_sources_prefers_fused_vehicle_and_keeps_aircraft():
    names = ["sensor_gps.latitude_deg", "sensor_gps.longitude_deg", "vehicle_global_position.lat",
             "vehicle_global_position.lon", "vehicle_global_position.alt", "estimator_global_position.lat",
             "estimator_global_position.lon", "home_position.lat", "home_position.lon",
             "adsb.AKJ645Y.lat", "adsb.AKJ645Y.lon", "adsb.AKJ645Y.geo_alt"]
    got = tracks.find_sources(names)
    assert [g[0] for g in got] == ["vehicle_global_position", "sensor_gps", "adsb.AKJ645Y"]
    assert got[2][3] == "adsb.AKJ645Y.geo_alt"


def test_values_at_cursor_on_real_flight(client, as_user, org, stores):  # noqa: F811
    """Value table readout: latest real sample at or before the cursor (checked against pyulog)."""
    import numpy as np
    from pyulog import ULog

    lead, pid = _setup(client, as_user, org)
    rid = _ingest(client, lead, pid, stores, "px4_v6x_hexa_flight.ulg")
    run = client.get(f"/runs/{rid}", headers=lead).json()
    alt = next(c for c in run["channels"] if c["name"] == "vehicle_global_position.alt")
    t = 400.0  # s from run start: mid-flight
    v = client.get(f"/runs/{rid}/values", params={"t": t, "channels": alt["id"]}, headers=lead).json()
    d = next(x for x in ULog(str(REAL / "px4_v6x_hexa_flight.ulg"), ["vehicle_global_position"]).data_list).data
    from app import parsers
    t0 = min(c.t_ns[0] for c in parsers.parse(str(REAL / "px4_v6x_hexa_flight.ulg"), "ulog") if len(c.t_ns))
    ts = d["timestamp"].astype(np.int64) * 1000
    i = int(np.searchsorted(ts, t0 + int(t * 1e9), side="right")) - 1
    assert v["values"][alt["id"]]["v"] == pytest.approx(float(d["alt"][i]))
    assert 0 <= v["values"][alt["id"]]["age_s"] < 1
    assert client.get(f"/runs/{rid}/values", params={"t": t, "channels": "nope"}, headers=lead).status_code == 422


def test_ardupilot_dataflash_track_on_real_flight():
    """Real ArduPlane log: the map gets the EKF position (POS), then AHR2, then raw GPS (fields Lat, Lng, Alt)."""
    import numpy as np

    from app import parsers

    chans = {c.name: c for c in parsers.parse(str(REAL / "ardupilot_plane_20170710.bin"), "dataflash")}
    got = tracks.find_sources(list(chans))
    assert [g[0] for g in got] == ["POS", "AHR2", "GPS"]  # CMD waypoints / TERR lookups are not vehicle tracks
    assert got[0][1:] == ("POS.Lat", "POS.Lng", "POS.Alt")
    lat, lon = chans["POS.Lat"].v, chans["POS.Lng"].v
    assert 38.46 < np.nanmin(lat) <= np.nanmax(lat) < 38.49  # Euboea, Greece
    assert 23.14 < np.nanmin(lon) <= np.nanmax(lon) < 23.17
