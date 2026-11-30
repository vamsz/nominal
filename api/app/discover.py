"""Auto-discovery of applications already sending data at REDline (runs inside the live agent).

Every MAVLink (14550-14559) and NMEA (10110-10119) UDP port that no live feed owns is listened on passively. Packets are
identified — MAVLink v1/v2 frames (HEARTBEAT → autopilot + vehicle type per system id) or NMEA 0183 / AIS sentences —
and a summary per port is published to Redis for the Connect page. Nothing is recorded here: one click on Connect
starts a feed, which takes the port over (the discovery socket is released first)."""

import json
import select
import socket
import threading
import time
from collections import Counter

AUTOPILOT = {0: "Generic MAVLink", 3: "ArduPilot", 12: "PX4", 4: "OpenPilot", 8: None}  # 8 = not an autopilot (a GCS)
VEHICLE = {
    0: "vehicle",
    1: "fixed-wing",
    2: "quadrotor",
    3: "coaxial",
    4: "helicopter",
    6: "ground station",
    10: "ground rover",
    11: "surface boat",
    12: "submarine",
    13: "hexarotor",
    14: "octorotor",
    15: "tricopter",
    19: "VTOL",
    20: "VTOL",
    21: "VTOL",
    22: "VTOL",
    29: "dodecarotor",
    35: "decarotor",
}
TTL_S = 15


def mavlink_frames(data: bytes):
    """(sysid, compid, msgid, payload) for every MAVLink v1 / v2 frame in a datagram."""
    i = 0
    while i + 8 <= len(data):
        stx = data[i]
        if stx == 0xFE:
            n = data[i + 1]
            yield data[i + 3], data[i + 4], data[i + 5], data[i + 6 : i + 6 + n]
            i += 8 + n
        elif stx == 0xFD and i + 12 <= len(data):
            n, incompat = data[i + 1], data[i + 2]
            msgid = data[i + 7] | data[i + 8] << 8 | data[i + 9] << 16
            yield data[i + 5], data[i + 6], msgid, data[i + 10 : i + 10 + n]
            i += 12 + n + (13 if incompat & 1 else 0)
        else:
            i += 1


def heartbeat(payload: bytes) -> tuple[int, int]:
    """(vehicle type, autopilot) — MAVLink 2 trims trailing zero bytes, so pad back to the 9-byte layout."""
    p = payload.ljust(9, b"\0")
    return p[4], p[5]


class PortState:
    def __init__(self, port: int):
        self.port, self.protocol = port, None
        self.senders: set[str] = set()
        self.packets, self.first, self.last = 0, time.time(), 0.0
        self.recent: list[float] = []
        self.systems: dict[int, dict] = {}
        self.sentences: Counter = Counter()

    def feed(self, data: bytes, sender: str):
        now = time.time()
        self.packets += 1
        self.last = now
        self.recent = [t for t in self.recent if now - t < 5] + [now]
        self.senders.add(sender)
        if data[:1] in (b"\xfe", b"\xfd"):
            self.protocol = "mavlink"
            for sysid, compid, msgid, payload in mavlink_frames(data):
                s = self.systems.setdefault(sysid, {"sysid": sysid, "messages": 0})
                s["messages"] += 1
                if msgid == 0:
                    vtype, ap = heartbeat(payload)
                    if AUTOPILOT.get(ap, "MAVLink") is not None:
                        s.update(
                            autopilot=AUTOPILOT.get(ap, f"autopilot {ap}"),
                            vehicle=VEHICLE.get(vtype, f"type {vtype}"),
                            compid=compid,
                        )
                    elif "autopilot" not in s:
                        s.update(autopilot=None, vehicle="ground station")
        elif data[:1] in (b"$", b"!"):
            self.protocol = "nmea"
            for line in data.decode("ascii", "replace").splitlines():
                if line[:1] in ("$", "!") and "," in line:
                    self.sentences[line[1 : line.index(",")]] += 1

    def summary(self) -> dict:
        vehicles = [s for s in self.systems.values() if s.get("autopilot")]
        if self.protocol == "mavlink":
            v = vehicles[0] if vehicles else None
            what = f"{v['autopilot']} {v['vehicle']} · sys {v['sysid']}" if v else "MAVLink (no vehicle heartbeat yet)"
        else:
            kinds = {s[2:] if s[:1] != "A" else s for s in self.sentences}
            what = (
                "AIS receiver"
                if any(s.startswith(("AIVDM", "AIVDO")) for s in self.sentences)
                else "NMEA 0183 instruments"
            ) + f" · {', '.join(sorted(kinds)[:6])}"
        return {
            "port": self.port,
            "protocol": self.protocol,
            "what": what,
            "senders": sorted(self.senders)[:5],
            "packets": self.packets,
            "rate_hz": round(len(self.recent) / 5, 1),
            "first_seen": self.first,
            "last_seen": self.last,
            "systems": sorted(self.systems.values(), key=lambda s: s["sysid"])[:8],
            "sentences": dict(self.sentences.most_common(8)),
        }


class Discovery(threading.Thread):
    def __init__(self, ports: list[int], publish):
        super().__init__(daemon=True, name="discovery")
        self.ports, self.publish = ports, publish
        self.owned: set[int] = set()
        self.socks: dict[int, socket.socket] = {}
        self.state: dict[int, PortState] = {}
        self.lock = threading.Lock()
        self.gen = self.seen_gen = 0  # cycles: a closed socket is only free once select() has let go of it

    def set_owned(self, ports: set[int]):
        """Ports a live feed uses (or is about to): close our socket on them; reopen the rest. Returns once the port
        is really free — on Linux a socket closed while another thread select()s on it stays bound until that select
        returns, and the feed's bind() would fail with EADDRINUSE."""
        with self.lock:
            self.owned = set(ports)
            closing = [p for p in self.socks if p in self.owned]
            for p in closing:
                self.socks.pop(p).close()
                self.state.pop(p, None)
            self.gen += 1
            target = self.gen
        if closing and self.is_alive():
            deadline = time.monotonic() + 3
            while self.seen_gen < target and time.monotonic() < deadline:
                time.sleep(0.02)

    def _bind(self):
        for p in self.ports:
            if p in self.owned or p in self.socks:
                continue
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.bind(("0.0.0.0", p))
                s.setblocking(False)
                self.socks[p] = s
            except OSError:
                s.close()  # someone else has it right now; try again next round

    def run(self):
        last_pub = 0.0
        while True:
            with self.lock:
                self.seen_gen = self.gen  # every socket closed before this point is out of the last select()
                self._bind()
                socks = dict(self.socks)
            if not socks:
                time.sleep(0.5)
                continue
            ready = select.select(list(socks.values()), [], [], 0.5)[0]
            with self.lock:
                for s in ready:
                    port = next((p for p, x in self.socks.items() if x is s), None)
                    if port is None:
                        continue
                    try:
                        while True:
                            data, addr = s.recvfrom(65535)
                            self.state.setdefault(port, PortState(port)).feed(data, addr[0])
                    except (BlockingIOError, OSError):
                        pass
                if time.time() - last_pub >= 1:
                    last_pub = time.time()
                    for st in self.state.values():
                        if st.protocol and time.time() - st.last < TTL_S:
                            self.publish(st.port, json.dumps(st.summary()))
