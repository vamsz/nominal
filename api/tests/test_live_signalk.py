"""Live Signal K: a vessel's Signal K server (TCP delta stream, port 8375) -> REDline. Real data: what the real
signalk-server 2.38 streamed when fed three real NMEA 0183 receiver captures (testdata/real/README.md). Positions are
checked against those NMEA sentences decoded here by hand, not by Signal K or REDline's NMEA parser."""
import json
import math
import socket
import threading
import time
import uuid

import pytest
from test_runs import REAL

from app import liveagent, tracks

LINES = (REAL / "signalk_deltas.jsonl").read_text().splitlines()


def _nmea_positions() -> set[tuple[float, float]]:
    """GGA / RMC / GLL lat-lon from the source captures, ddmm.mmmm -> degrees."""
    def deg(v, hemi, w):
        return (int(v[:w]) + float(v[w:]) / 60) * (-1 if hemi in "SW" else 1)

    out = set()
    for f in ("nmea_furuno_gnss.nmea", "nmea_hemisphere_compass.nmea", "nmea_sounder_dbt.nmea"):
        for ln in (REAL / f).read_text(errors="replace").splitlines():
            p = ln.split("*")[0].split(",")
            i = {"GGA": 2, "RMC": 3, "GLL": 1}.get(p[0][3:6])
            if i and len(p) > i + 3 and p[i] and p[i + 2]:
                out.add((round(deg(p[i], p[i + 1], 2), 6), round(deg(p[i + 2], p[i + 3], 3), 6)))
    return out


def _samples():
    st, out = {}, {}
    for ln in LINES:
        for name, unit, _, v in liveagent.signalk_samples(ln, st, 1):
            out.setdefault(name, []).append((unit, v))
    return st, out


def test_deltas_to_samples_in_si_units():
    st, out = _samples()
    assert st["self"].startswith("vessels.urn:mrn:signalk:uuid:")  # learned from the server's hello
    lat, lon = out["navigation.position.latitude"], out["navigation.position.longitude"]
    assert len(lat) == len(lon) > 150 and lat[0][0] == "deg"
    got = {(round(a[1], 6), round(b[1], 6)) for a, b in zip(lat, lon, strict=True)}
    assert got and got <= _nmea_positions()  # every position Signal K streamed is one the receivers sent
    assert out["environment.depth.belowTransducer"][0][0] == "m" and out["navigation.speedOverGround"][0][0] == "m/s"
    assert out["navigation.courseOverGroundTrue"][0][0] == "rad"
    assert all(0 <= v <= 2 * math.pi for _, v in out["navigation.courseOverGroundTrue"])
    assert not any(n.startswith(("providers.", "navigation.datetime")) for n in out)  # server stats / text dropped


def test_other_vessels_become_ais_tracks():
    st = {"self": "vessels.urn:mrn:signalk:uuid:own"}
    d = json.dumps({"context": "vessels.urn:mrn:imo:mmsi:230035780", "updates": [{"values": [
        {"path": "navigation.position", "value": {"latitude": 60.1, "longitude": 24.9}},
        {"path": "navigation.speedOverGround", "value": 5.1}]}]})
    got = {n: (u, v) for n, u, _, v in liveagent.signalk_samples(d, st, 7)}
    assert got == {"ais.230035780.lat": ("deg", 60.1), "ais.230035780.lon": ("deg", 24.9),
                   "ais.230035780.navigation.speedOverGround": ("m/s", 5.1)}


def test_own_position_is_the_vehicle_track():
    assert tracks.find_sources(["navigation.position.latitude", "navigation.position.longitude"])[0][0] \
        in tracks.VEHICLE_SOURCES


def test_signalk_tcp_feed_subscribes_and_reads(monkeypatch):
    srv = socket.create_server(("127.0.0.1", 0))
    port, asked = srv.getsockname()[1], []

    def server():  # what signalk-server does on 8375: hello, then deltas once subscribed
        conn, _ = srv.accept()
        conn.sendall((LINES[0] + "\r\n").encode())
        conn.settimeout(3)
        asked.append(json.loads(conn.recv(4096).decode().splitlines()[0]))
        for i in range(1, len(LINES), 100):
            conn.sendall(("\r\n".join(LINES[i:i + 100]) + "\r\n").encode())
        time.sleep(0.5)
        conn.close()

    threading.Thread(target=server, daemon=True).start()
    feed = liveagent.Feed(uuid.uuid4(), {"kind": "signalk_tcp", "host": "127.0.0.1", "port": port})
    got: dict = {}
    monkeypatch.setattr(feed, "flush", lambda arrays=None: (
        [got.setdefault(k, []).extend(v[1]) for k, v in feed.buf.items()],
        feed.buf.clear()))
    th = threading.Thread(target=liveagent.signalk_tcp, args=(feed,), daemon=True)
    th.start()
    time.sleep(1.5)
    feed.stop.set()
    th.join(3)
    feed.flush()
    assert asked and asked[0]["subscribe"][0]["path"] == "*"
    assert len(got["navigation.position.latitude"]) == len(_samples()[1]["navigation.position.latitude"])


@pytest.mark.parametrize("body,code", [({"kind": "signalk_tcp"}, 422),
                                        ({"kind": "signalk_tcp", "host": "boat.local"}, 201)])
def test_signalk_start_rules(client, as_user, org, body, code):
    lead = as_user(org, "lead", "program_lead")
    pid = client.post("/programs", json={"name": "Sea trials SK"}, headers=lead).json()["id"]
    r = client.post(f"/programs/{pid}/live", json=body, headers=lead)
    assert r.status_code == code
    if code == 201:
        assert r.json()["source"]["port"] == 8375
