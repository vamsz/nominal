"""NMEA 0183 + AIS (!AIVDM/!AIVDO) → samples. Standard library only (air-gapped, no third-party decoder).

One stateful parser serves files and live streams:
- checksums verified (bad sentences counted, never used)
- time: RMC/GGA/GLL/GNS/ZDA UTC time + RMC/ZDA date; NMEA 4.0 tag blocks (\\c:<unix>\\) win; live streams use
  arrival time. Sentences with no time yet are counted as untimed and dropped (never invented)
- channels are named by sentence type, not talker: GGA.lat, DBT.depth_m, HDT.heading_deg, ais.<mmsi>.sog_kn
"""

import re
from datetime import UTC, date, datetime, timedelta

KN = 0.514444  # m/s per knot
_TAG = re.compile(r"^\\([^\\]*)\\")


def checksum_ok(s: str) -> bool:
    if "*" not in s:
        return False
    body, cs = s[1:].rsplit("*", 1)
    x = 0
    for ch in body:
        x ^= ord(ch)
    return cs[:2].upper() == f"{x:02X}"


def _f(v: str) -> float | None:
    try:
        return float(v) if v not in ("", None) else None
    except ValueError:
        return None


def _latlon(v: str, hemi: str) -> float | None:
    x = _f(v)
    if x is None or hemi not in "NSEW" or not hemi:
        return None
    d = int(x // 100)
    deg = d + (x - d * 100) / 60
    return -deg if hemi in "SW" else deg


def _tod(v: str) -> float | None:
    if len(v) < 6:
        return None
    try:
        return int(v[0:2]) * 3600 + int(v[2:4]) * 60 + float(v[4:])
    except ValueError:
        return None


# ---------- AIS (ITU-R M.1371) ----------

_SIXBIT_TEXT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"


def _bits(payload: str, fill: int) -> str:
    out = []
    for c in payload:
        v = ord(c) - 48
        if v > 40:
            v -= 8
        out.append(f"{v & 0x3F:06b}")
    b = "".join(out)
    return b[:len(b) - fill] if fill else b


def _u(b: str, s: int, n: int) -> int | None:
    return int(b[s:s + n], 2) if len(b) >= s + n else None


def _i(b: str, s: int, n: int) -> int | None:
    v = _u(b, s, n)
    return None if v is None else v - (1 << n) if v >= 1 << (n - 1) else v


def _text(b: str, s: int, n: int) -> str | None:
    if len(b) < s + n:
        return None
    t = "".join(_SIXBIT_TEXT[int(b[k:k + 6], 2)] for k in range(s, s + n, 6))
    return t.rstrip("@ ").replace("@", " ").strip() or None


def _pos(b: str, lon_at: int, lat_at: int) -> tuple[float | None, float | None]:
    lon, lat = _i(b, lon_at, 28), _i(b, lat_at, 27)
    lon = None if lon is None or lon == 108600000 else lon / 600000
    lat = None if lat is None or lat == 54600000 else lat / 600000
    return lon, lat


def decode_ais(payload: str, fill: int = 0) -> dict | None:
    """Payload of one complete message → dict (None fields = not available). Types 1-5, 18, 19, 21, 24."""
    b = _bits(payload, fill)
    t = _u(b, 0, 6)
    if t is None:
        return None
    m: dict = {"type": t, "mmsi": _u(b, 8, 30)}
    if t in (1, 2, 3):
        lon, lat = _pos(b, 61, 89)
        sog, cog, hdg = _u(b, 50, 10), _u(b, 116, 12), _u(b, 128, 9)
        m.update(nav_status=_u(b, 38, 4), sog_kn=None if sog == 1023 else sog / 10, lon=lon, lat=lat,
                 cog_deg=None if cog == 3600 else cog / 10, heading_deg=None if hdg == 511 else hdg)
    elif t in (18, 19):
        lon, lat = _pos(b, 57, 85)
        sog, cog, hdg = _u(b, 46, 10), _u(b, 112, 12), _u(b, 124, 9)
        m.update(sog_kn=None if sog == 1023 else sog / 10, lon=lon, lat=lat,
                 cog_deg=None if cog == 3600 else cog / 10, heading_deg=None if hdg == 511 else hdg)
        if t == 19:
            m.update(name=_text(b, 143, 120), ship_type=_u(b, 263, 8))
    elif t == 4:
        lon, lat = _pos(b, 79, 107)
        m.update(lon=lon, lat=lat)
    elif t == 5:
        m.update(callsign=_text(b, 70, 42), name=_text(b, 112, 120), ship_type=_u(b, 232, 8),
                 to_bow=_u(b, 240, 9), to_stern=_u(b, 249, 9), to_port=_u(b, 258, 6), to_starboard=_u(b, 264, 6),
                 draught_m=(_u(b, 294, 8) or 0) / 10, destination=_text(b, 302, 120))
    elif t == 21:
        lon, lat = _pos(b, 164, 192)
        name = _text(b, 43, 120) or ""
        if len(b) >= 278:  # name extension: up to 14 more characters after bit 272
            name += _text(b, 272, (len(b) - 272) // 6 * 6) or ""
        m.update(aid_type=_u(b, 38, 5), name=name or None, lon=lon, lat=lat)
    elif t == 24:
        part = _u(b, 38, 2)
        m["part"] = part
        if part == 0:
            m["name"] = _text(b, 40, 120)
        elif part == 1:
            m.update(ship_type=_u(b, 40, 8), callsign=_text(b, 90, 42))
    return m


AIS_FIELDS = (("lat", "deg"), ("lon", "deg"), ("sog_kn", "kn"), ("cog_deg", "deg"), ("heading_deg", "deg"),
              ("nav_status", ""))
STATIC = ("name", "callsign", "ship_type", "destination", "draught_m", "to_bow", "to_stern")


# ---------- NMEA 0183 sentences ----------

class Parser:
    """feed(line[, now_ns]) → [(channel, unit, t_ns, value)]. Keep one instance per file / per live stream."""

    def __init__(self, day: date | None = None):
        self.day, self.tod_last = day, None
        self.t_ns: int | None = None
        self.frags: dict[tuple, list] = {}
        self.vessels: dict[int, dict] = {}  # AIS static data: names, call signs, types
        self.counts: dict[str, int] = {}
        self.bad = self.untimed = 0

    def _set_time(self, tod: float | None):
        if tod is None or self.day is None:
            return
        if self.tod_last is not None and tod < self.tod_last - 43200:  # crossed midnight UTC
            self.day += timedelta(days=1)
        self.tod_last = tod
        base = datetime(self.day.year, self.day.month, self.day.day, tzinfo=UTC).timestamp()
        self.t_ns = int(round((base + tod) * 1e9))

    def feed(self, raw: str, now_ns: int | None = None) -> list[tuple[str, str, int, float]]:
        line = raw.strip()
        tag_t = None
        if line.startswith("\\") and (m := _TAG.match(line)):  # NMEA 4.0 tag block: \s:src,c:1609459200*hh\
            for kv in m.group(1).split("*")[0].split(","):
                if kv.startswith("c:"):
                    c = _f(kv[2:])
                    tag_t = int(c * 1e9 if c < 1e11 else c * 1e6) if c else None  # s or ms
            line = line[m.end():]
        if not line or line[0] not in "$!":
            return []
        if not checksum_ok(line):
            self.bad += 1
            return []
        f = line[1:line.rindex("*")].split(",")
        head = f[0]
        if head.startswith("P") or len(head) < 5:
            return []  # proprietary ($PXXX) / malformed
        kind = head[2:5] if line[0] == "$" else head[2:5]  # talker-independent: GPRMC, GNRMC, INRMC → RMC
        self.counts[kind] = self.counts.get(kind, 0) + 1
        out: list[tuple[str, float, str]] = []  # (name, value, unit) before time is attached

        def put(name, v, unit=""):
            if v is not None:
                out.append((name, float(v), unit))

        g = f + [""] * 20  # pad: absent trailing fields are just empty
        if kind == "VDM" or kind == "VDO":
            msg = self._ais(g)
            if msg and msg.get("mmsi"):
                mm = msg["mmsi"]
                for k in STATIC:
                    if msg.get(k) not in (None, ""):
                        self.vessels.setdefault(mm, {})[k] = msg[k]
                for k, unit in AIS_FIELDS:
                    put(f"ais.{mm}.{k}", msg.get(k), unit)
        elif kind == "RMC":
            if g[9] and len(g[9]) == 6:
                try:
                    self.day = date(2000 + int(g[9][4:6]), int(g[9][2:4]), int(g[9][0:2]))
                except ValueError:
                    pass
            self._set_time(_tod(g[1]))
            if g[2] == "A":
                put("RMC.lat", _latlon(g[3], g[4]), "deg")
                put("RMC.lon", _latlon(g[5], g[6]), "deg")
                put("RMC.sog_kn", _f(g[7]), "kn")
                put("RMC.cog_deg", _f(g[8]), "deg")
        elif kind == "GGA":
            self._set_time(_tod(g[1]))
            q = _f(g[6])
            put("GGA.fix_quality", q)
            put("GGA.satellites", _f(g[7]))
            put("GGA.hdop", _f(g[8]))
            if q:
                put("GGA.lat", _latlon(g[2], g[3]), "deg")
                put("GGA.lon", _latlon(g[4], g[5]), "deg")
                put("GGA.alt_m", _f(g[9]), "m")
        elif kind == "GLL":
            self._set_time(_tod(g[5]))
            if g[6] in ("A", ""):
                put("GLL.lat", _latlon(g[1], g[2]), "deg")
                put("GLL.lon", _latlon(g[3], g[4]), "deg")
        elif kind == "GNS":
            self._set_time(_tod(g[1]))
            put("GNS.lat", _latlon(g[2], g[3]), "deg")
            put("GNS.lon", _latlon(g[4], g[5]), "deg")
            put("GNS.satellites", _f(g[7]))
            put("GNS.alt_m", _f(g[9]), "m")
        elif kind == "ZDA":
            try:
                self.day = date(int(g[4]), int(g[3]), int(g[2]))
            except ValueError:
                pass
            self._set_time(_tod(g[1]))
        elif kind == "VTG":
            put("VTG.cog_deg", _f(g[1]), "deg")
            put("VTG.sog_kn", _f(g[5]), "kn")
        elif kind == "HDT":
            put("HDT.heading_deg", _f(g[1]), "deg")
        elif kind == "HDM":
            put("HDM.heading_mag_deg", _f(g[1]), "deg")
        elif kind == "HDG":
            put("HDG.heading_mag_deg", _f(g[1]), "deg")
        elif kind == "ROT":
            if g[2] in ("A", ""):
                put("ROT.rate_deg_min", _f(g[1]), "deg/min")
        elif kind == "DBT":
            m_ = _f(g[3])
            ft = _f(g[1])
            put("DBT.depth_m", m_ if m_ is not None else (ft * 0.3048 if ft is not None else None), "m")
        elif kind == "DPT":
            put("DPT.depth_m", _f(g[1]), "m")
            put("DPT.offset_m", _f(g[2]), "m")
        elif kind == "MTW":
            put("MTW.water_temp_c", _f(g[1]), "°C")
        elif kind == "MWV":
            if g[5] in ("A", ""):
                ref = "true" if g[2] == "T" else "rel"
                spd = _f(g[3])
                to_ms = {"N": KN, "K": 1 / 3.6, "M": 1.0}.get(g[4], None)
                put(f"MWV.wind_angle_{ref}_deg", _f(g[1]), "deg")
                put(f"MWV.wind_speed_{ref}_ms", spd * to_ms if spd is not None and to_ms else None, "m/s")
        elif kind == "VHW":
            put("VHW.water_speed_kn", _f(g[5]), "kn")
        elif kind == "XDR":  # transducer groups: type, value, unit, name
            units = {"D": "deg", "C": "°C", "B": "bar", "P": "Pa", "V": "V", "A": "A", "H": "%", "M": "m"}
            for k in range(1, len(f) - 3, 4):
                name = (f[k + 3] or f[k] or "x").replace(".", "_")
                put(f"XDR.{name}", _f(f[k + 1]), units.get(f[k + 2], ""))
        if not out:
            return []
        t = tag_t or now_ns or self.t_ns
        if t is None:
            self.untimed += len(out)
            return []
        return [(name, unit, t, v) for name, v, unit in out]

    def _ais(self, g: list[str]) -> dict | None:
        try:
            total, num = int(g[1]), int(g[2])
            fill = int(g[6] or 0)
        except ValueError:
            return None
        if total == 1:
            return decode_ais(g[5], fill)
        key = (g[3], g[4])  # sequential message id + radio channel
        parts = self.frags.setdefault(key, [None] * total)
        if len(parts) != total or not 1 <= num <= total:
            self.frags.pop(key, None)
            return None
        parts[num - 1] = (g[5], fill)
        if all(parts):
            self.frags.pop(key)
            return decode_ais("".join(p for p, _ in parts), parts[-1][1])
        return None


def first_date(lines) -> date | None:
    """Pre-scan a file for its UTC date (RMC/ZDA) so fixes before the first dated sentence still get a date."""
    for line in lines:
        s = line.strip()
        if s[:1] == "\\" and (m := _TAG.match(s)):
            s = s[m.end():]
        if len(s) < 6 or s[0] != "$" or not checksum_ok(s):
            continue
        f = s[1:s.rindex("*")].split(",") + [""] * 10
        try:
            if f[0][2:5] == "RMC" and len(f[9]) == 6:
                return date(2000 + int(f[9][4:6]), int(f[9][2:4]), int(f[9][0:2]))
            if f[0][2:5] == "ZDA":
                return date(int(f[4]), int(f[3]), int(f[2]))
        except ValueError:
            continue
    return None


def looks_like_nmea(head: bytes) -> bool:
    for line in head.decode("ascii", "replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("\\") and (m := _TAG.match(s)):
            s = s[m.end():]
        return s[:1] in ("$", "!") and "*" in s
    return False
