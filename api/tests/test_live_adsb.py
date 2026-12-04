"""Live ADS-B from a receiver's SBS/BaseStation port (dump1090 / readsb / PiAware / Virtual Radar Server, TCP 30003).
Real data: the SBS lines the real readsb decoder produced from real recorded Mode S messages (easyJet EZY85MH,
Germany -> Netherlands, 2016-03-14; testdata/real/README.md), served over a real TCP socket to the live agent."""
import socket
import threading
import time
import uuid

import pytest
from test_runs import REAL

from app import liveagent

SBS = REAL / "adsb_readsb_delft.sbs"
LINES = SBS.read_text().splitlines()


def _fields(kind: str):
    return [ln.split(",") for ln in LINES if ln.startswith(f"MSG,{kind},")]


def test_sbs_lines_to_samples_with_si_units():
    t = 1_700_000_000_000_000_000
    out = {}
    for ln in LINES:
        for name, unit, ts, v in liveagent.sbs_samples(ln, t):
            out.setdefault(name, []).append((unit, ts, v))
    pos = [f for f in _fields("3") if f[14]]
    assert len(out["adsb.406B90.lat"]) == len(pos) == 832
    assert [v for _, _, v in out["adsb.406B90.lon"]] == [float(f[15]) for f in pos]
    assert all(51 < v < 52 for _, _, v in out["adsb.406B90.lat"])  # over the Rhine to Rotterdam
    unit, _, alt = out["adsb.406B90.baro_alt"][0]
    assert unit == "m" and alt == pytest.approx(int(_fields("3")[0][11]) * 0.3048)  # feet -> metres
    vel = _fields("4")[0]
    unit, _, spd = out["adsb.406B90.speed"][0]
    assert unit == "m/s" and spd == pytest.approx(float(vel[12]) * 0.514444)
    assert out["adsb.406B90.track"][0][2] == float(vel[13])
    assert liveagent.sbs_samples("MSG,1,1,1,406B90,1,,,,,EZY85MH ,,,,,,,,,,,0", t) == []  # identity only: no numbers
    assert liveagent.sbs_samples("garbage", t) == [] and liveagent.sbs_samples("", t) == []


def test_sbs_tcp_feed_reads_a_real_receiver_stream(monkeypatch):
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]

    def receiver():  # what readsb does on 30003: accept, then write lines
        conn, _ = srv.accept()
        for i in range(0, len(LINES), 50):
            conn.sendall(("\r\n".join(LINES[i:i + 50]) + "\r\n").encode())
        time.sleep(0.5)
        conn.close()

    threading.Thread(target=receiver, daemon=True).start()
    feed = liveagent.Feed(uuid.uuid4(), {"kind": "sbs_tcp", "host": "127.0.0.1", "port": port})
    got: dict = {}
    monkeypatch.setattr(feed, "flush", lambda arrays=None: (
        [got.setdefault(k, []).extend(v[1]) for k, v in feed.buf.items()],
        feed.buf.clear()))
    saved: dict = {}
    monkeypatch.setattr(liveagent, "_save_meta", lambda run_id, key, items: saved.setdefault(key, {}).update(items))
    th = threading.Thread(target=liveagent.sbs_tcp, args=(feed,), daemon=True)
    th.start()
    time.sleep(1.5)
    feed.stop.set()
    th.join(3)
    feed.flush()
    assert len(got["adsb.406B90.lat"]) == 832 and len(got["adsb.406B90.speed"]) == len(_fields("4"))
    assert saved == {"aircraft": {"406B90": {"callsign": "EZY85MH"}}}  # MSG,1 identity, saved once


def test_sbs_start_rules(client, as_user, org):
    lead = as_user(org, "lead", "program_lead")
    pid = client.post("/programs", json={"name": "Range air picture"}, headers=lead).json()["id"]
    assert client.post(f"/programs/{pid}/live", json={"kind": "sbs_tcp"},
                       headers=lead).status_code == 422  # host needed
    bad = client.post(f"/programs/{pid}/live", json={"kind": "sbs_tcp", "host": "a b;rm"}, headers=lead)
    assert bad.status_code == 422
    r = client.post(f"/programs/{pid}/live", json={"kind": "sbs_tcp", "host": "piaware.local"}, headers=lead)
    assert r.status_code == 201 and r.json()["source"] == {**r.json()["source"], "host": "piaware.local", "port": 30003}
