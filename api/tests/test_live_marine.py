"""Live maritime sources on real data: the real Humminbird fishfinder capture sent over a real UDP socket into the
live agent's NMEA listener, and a real Digitraffic AIS snapshot (Baltic) through the connector's converter."""

import json
import socket
import threading
import time
import uuid

from test_runs import REAL

from app import liveagent


def _free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_nmea_udp_listener_with_real_fishfinder_stream(monkeypatch):
    port = _free_udp_port()
    feed = liveagent.Feed(uuid.uuid4(), {"kind": "nmea_udp", "port": port})
    got: list = []
    monkeypatch.setattr(feed, "flush", lambda arrays=None: (got.extend(feed.buf.items()), feed.buf.clear()))
    monkeypatch.setattr(liveagent, "_save_vessels", lambda *a: None)
    th = threading.Thread(target=liveagent.nmea_udp, args=(feed,), daemon=True)
    th.start()
    time.sleep(0.3)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    lines = [ln for ln in (REAL / "nmea_humminbird_m37.nmea").read_text().splitlines() if ln.startswith("$")]
    t0 = time.time_ns()
    for i in range(0, len(lines), 10):  # bursts, as a multiplexer sends them
        tx.sendto(("\r\n".join(lines[i:i + 10]) + "\r\n").encode(), ("127.0.0.1", port))
    time.sleep(0.6)
    feed.stop.set()
    th.join(2)
    feed.flush()
    samples = {}
    for name, (ts, vs, unit) in got:
        samples.setdefault(name, ([], [], unit))[0].extend(ts)
        samples[name][1].extend(vs)
    depth = samples["DPT.depth_m"]
    n_dpt = sum(1 for ln in lines if ln[3:6] == "DPT")  # live: even the sounding before the first fix is timed
    assert len(depth[1]) == n_dpt == 33 and min(depth[1]) == 2.0 and max(depth[1]) == 2.6
    assert all(t >= t0 for t in depth[0])  # live: stamped on arrival
    assert samples["RMC.sog_kn"][2] == "kn"


def test_digitraffic_snapshot_to_ais_samples():
    doc = json.loads((REAL / "ais_digitraffic_baltic.json").read_text())
    gulf_of_finland = [59.0, 22.0, 61.0, 30.0]
    seen: dict[int, int] = {}
    samples = liveagent.digitraffic_samples(doc, gulf_of_finland, seen)
    inside = [f for f in doc["features"] if 59 <= f["geometry"]["coordinates"][1] <= 61
              and 22 <= f["geometry"]["coordinates"][0] <= 30]
    assert inside and len(seen) == len({f["properties"]["mmsi"] for f in inside})
    lats = [v for n, _, _, v in samples if n.endswith(".lat")]
    assert lats and all(59 <= x <= 61 for x in lats)
    assert all(v != 511 for n, _, _, v in samples if n.endswith(".heading_deg"))  # 511 = not available, dropped
    assert liveagent.digitraffic_samples(doc, gulf_of_finland, seen) == []  # nothing new on the same snapshot


def test_marine_live_start_rules(client, as_user, org, monkeypatch):
    from app import connections

    lead = as_user(org, "lead", "program_lead")
    pid = client.post("/programs", json={"name": "Sea trials"}, headers=lead).json()["id"]
    assert client.post(f"/programs/{pid}/live", json={"kind": "nmea_udp", "port": 14550},
                       headers=lead).status_code == 422  # MAVLink range is not NMEA
    assert client.post(f"/programs/{pid}/live", json={"kind": "ais_digitraffic"}, headers=lead).status_code == 422
    monkeypatch.setattr(connections, "INTERNET", False)
    assert client.post(f"/programs/{pid}/live", json={"kind": "ais_digitraffic", "bbox": [59, 22, 61, 30]},
                       headers=lead).status_code == 403


def test_quiet_feeds_close_automatically(client, as_user, org, monkeypatch):
    """A feed that stopped sending is closed and saved; one that is still sending stays live."""
    import time
    from datetime import UTC, datetime, timedelta

    from app import live
    from app.db import SessionLocal
    from app.models import Run

    lead = as_user(org, "lead", "program_lead")
    pid = client.post("/programs", json={"name": "Quiet"}, headers=lead).json()["id"]
    quiet = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "quiet"}, headers=lead).json()["id"]
    busy = client.post(f"/programs/{pid}/live", json={"kind": "push", "name": "busy"}, headers=lead).json()["id"]
    with SessionLocal() as db:
        for rid in (quiet, busy):
            db.get(Run, uuid.UUID(rid)).created_at = datetime.now(UTC) - timedelta(hours=2)
        db.commit()
    monkeypatch.setattr(live, "last_rx", lambda rid: time.time() - 5 if str(rid) == busy else None)
    monkeypatch.setattr(live, "publish", lambda *a: None)
    from app import worker
    monkeypatch.setattr(worker, "enqueue", lambda *a, **k: None)  # other tests' feeds may close too: no real queue
    monkeypatch.setattr(liveagent, "AGENT_START", time.time())
    assert liveagent.close_idle() == []  # just restarted: grace period, nothing closed yet
    monkeypatch.setattr(liveagent, "AGENT_START", 0.0)
    closed = liveagent.close_idle()
    assert uuid.UUID(quiet) in closed and uuid.UUID(busy) not in closed
    q = client.get(f"/runs/{quiet}", headers=lead).json()
    assert q["status"] == "failed" and "no data received" in q["error"]  # never sent anything
    assert client.get(f"/runs/{busy}", headers=lead).json()["status"] == "live"
