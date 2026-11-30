"""Auto-discovery on real traffic: the ArduSub bench MAVLink log (rust-mavlink test data) and gpsd's real AIS and
fishfinder NMEA captures, replayed as UDP datagrams the way QGroundControl / an AIS receiver would send them."""

import json
import socket
import time

from test_runs import REAL

from app import discover


def tlog_datagrams(path, limit=400):
    """A .tlog is [8-byte µs timestamp][one MAVLink frame] repeated: each frame is what went over the wire."""
    b, i, out = path.read_bytes(), 0, []
    while i + 10 < len(b) and len(out) < limit:
        stx, n = b[i + 8], b[i + 9]
        size = 8 + n if stx == 0xFE else 12 + n + (13 if b[i + 10] & 1 else 0)
        out.append(b[i + 8:i + 8 + size])
        i += 8 + size
    return out


def test_real_ardusub_traffic_is_identified():
    st = discover.PortState(14551)
    for d in tlog_datagrams(REAL / "ardusub_bench.tlog"):
        st.feed(d, "10.0.0.7")
    s = st.summary()
    assert s["protocol"] == "mavlink" and s["senders"] == ["10.0.0.7"]
    vehicle = next(x for x in s["systems"] if x.get("autopilot"))
    assert vehicle["autopilot"] == "ArduPilot" and vehicle["vehicle"] == "submarine"  # BlueROV-class ArduSub
    assert s["what"].startswith("ArduPilot submarine · sys ")


def test_real_ais_and_instrument_nmea_are_identified():
    ais = discover.PortState(10110)
    for line in (REAL / "ais_gpsd_sample.aivdm").read_text(encoding="utf-8").splitlines():
        if line.startswith("!AIVDM"):
            ais.feed(line.encode(), "192.168.1.20")
    assert ais.summary()["what"].startswith("AIS receiver")
    fish = discover.PortState(10111)
    for line in (REAL / "nmea_humminbird_m37.nmea").read_text(encoding="latin-1").splitlines()[:200]:
        if line.startswith("$"):
            fish.feed(line.encode(), "192.168.1.21")
    s = fish.summary()
    assert s["what"].startswith("NMEA 0183 instruments") and "RMC" in s["what"] and s["sentences"]


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_discovery_thread_hears_traffic_and_steps_aside_for_a_feed():
    port, seen = free_port(), {}
    d = discover.Discovery([port], lambda p, doc: seen.__setitem__(p, json.loads(doc)))
    d.start()
    time.sleep(0.3)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for dg in tlog_datagrams(REAL / "ardusub_bench.tlog", 200):
        tx.sendto(dg, ("127.0.0.1", port))
    for _ in range(40):
        if seen.get(port, {}).get("packets", 0) >= 150:
            break
        time.sleep(0.1)
    assert seen[port]["what"].startswith("ArduPilot submarine")
    d.set_owned({port})  # a feed is about to record this port: discovery must let go
    feed = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    feed.bind(("0.0.0.0", port))  # would raise if discovery still held it
    feed.close()
    tx.close()


def test_connect_endpoint_lists_what_the_agent_hears(client, as_user, org, monkeypatch):
    from app import live

    st = discover.PortState(14552)
    for dg in tlog_datagrams(REAL / "ardusub_bench.tlog", 100):
        st.feed(dg, "10.0.0.7")

    class R:
        def mget(self, keys):
            return [json.dumps(st.summary()) if k == f"{live.DISCOVER_KEY}14552" else None for k in keys]

        def get(self, k):  # heartbeat / last-receive lookups: nothing stored in this test
            return None

        def exists(self, k):
            return 0

    monkeypatch.setattr(live, "_redis", lambda: R())
    lead = as_user(org, "lead", "program_lead")
    d = client.get("/connect/discovered", headers=lead).json()
    assert d["mavlink_ports"] == [14550, 14559] and d["nmea_ports"] == [10110, 10119]
    assert [s["port"] for s in d["sources"]] == [14552] and d["sources"][0]["what"].startswith("ArduPilot submarine")
    assert client.get("/connect/discovered", headers=as_user(org, "govt", "external_viewer")).status_code == 403


def test_connected_app_shows_waiting_then_connected(client, as_user, org, monkeypatch):
    """Connect on QGroundControl creates its feed at once (tagged with the app); it reads as connected only once the
    agent has actually received data on its port."""
    from app import live

    rx: dict[str, str] = {}
    st = discover.PortState(14553)
    for dg in tlog_datagrams(REAL / "ardusub_bench.tlog", 50):
        st.feed(dg, "10.0.0.7")

    class R:
        def mget(self, keys):  # discovery still has a word on 14553 from before the feed took it over
            return [json.dumps(st.summary()) if k.endswith(":14553") else None for k in keys]

        def get(self, k):
            return rx.get(k)

        def exists(self, k):
            return 0

    monkeypatch.setattr(live, "_redis", lambda: R())
    from test_live import _program

    lead, pid = _program(client, as_user, org)
    f = client.post(f"/programs/{pid}/live", headers=lead,
                    json={"kind": "mavlink_udp", "port": 14553, "name": "QGroundControl", "app": "qgc"}).json()
    assert f["source"]["app"] == "qgc"

    def mine():
        feeds = client.get("/connect/discovered", headers=lead).json()["feeds"]
        return next(x for x in feeds if x["run_id"] == f["id"])

    w = mine()
    assert w["app"] == "qgc" and w["port"] == 14553 and w["connected"] is False and w["received_age_s"] is None
    assert client.get("/connect/discovered", headers=lead).json()["sources"] == []  # the feed owns :14553 now
    rx[f"live:rx:{f['id']}"] = str(time.time())  # the agent heard a packet
    assert mine()["connected"] is True
    rx[f"live:rx:{f['id']}"] = str(time.time() - 60)  # vehicle went quiet
    assert mine()["connected"] is False
    bad = client.post(f"/programs/{pid}/live", headers=lead, json={"kind": "push", "app": "Q G C"})
    assert bad.status_code == 422
