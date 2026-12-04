"""Space: CCSDS OEM (Orbit Ephemeris Message, KVN) and TLE (two-line elements, SGP4) -> orbit channels + ground track.

Channels per object: sat.<NAME>.x/y/z (km) + vx/vy/vz (km/s) in the file's inertial frame, and lat/lon (deg) + alt (m)
on WGS84 for the map. Frames: TEME (TLE) or EME2000/J2000 (OEM; IAU-76 precession) -> Earth-fixed by GMST (IAU-82).
ponytail: nutation, UT1-UTC and polar motion ignored (< ~1 km on the ground track); OEM XML, OPM/OMM not read.
"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime

import numpy as np

from .parsers import Channel

TLE_WINDOW_S, TLE_STEP_S = 86_400, 30  # a TLE has no span: one day from the earliest epoch, every 30 s
_OEM_FRAMES = {"EME2000", "J2000", "GCRF", "ICRF", "TEME"}


def _name(s: str) -> str:
    return re.sub(r"[.\s]+", "_", s.strip()).strip("_") or "object"


def _utc_ns(s: str) -> int:
    s = s.strip().rstrip("Z")
    if re.fullmatch(r"\d{4}-\d{3}T.*", s):  # day-of-year form
        dt = datetime.strptime(s[:8], "%Y-%j").replace(tzinfo=UTC)
        h, m, sec = s[9:].split(":")
        return int(dt.timestamp() * 1e9) + int((int(h) * 3600 + int(m) * 60 + float(sec)) * 1e9)
    base, _, frac = s.partition(".")
    dt = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    return int(dt.timestamp()) * 1_000_000_000 + int((frac + "000000000")[:9] if frac else 0)


def gmst(t_ns: np.ndarray) -> np.ndarray:
    """Greenwich mean sidereal time (rad), IAU-82, UTC used as UT1."""
    d = np.asarray(t_ns, dtype=np.float64) / 86400e9 + 2440587.5 - 2451545.0  # days since J2000.0
    tu = d / 36525.0
    s = 67310.54841 + (876600 * 3600 + 8640184.812866) * tu + 0.093104 * tu**2 - 6.2e-6 * tu**3
    return np.mod(np.deg2rad(s / 240.0), 2 * np.pi)


def _precession(t_ns: np.ndarray) -> np.ndarray:
    """IAU-76 precession matrices EME2000 -> mean of date, shape (n, 3, 3)."""
    t = (np.asarray(t_ns, dtype=np.float64) / 86400e9 + 2440587.5 - 2451545.0) / 36525.0
    a = np.deg2rad(1 / 3600)
    zeta = (2306.2181 * t + 0.30188 * t**2 + 0.017998 * t**3) * a
    z = (2306.2181 * t + 1.09468 * t**2 + 0.018203 * t**3) * a
    th = (2004.3109 * t - 0.42665 * t**2 - 0.041833 * t**3) * a
    cz, sz, cZ, sZ, ct, st = np.cos(zeta), np.sin(zeta), np.cos(z), np.sin(z), np.cos(th), np.sin(th)
    return np.stack([
        np.stack([cZ * ct * cz - sZ * sz, -cZ * ct * sz - sZ * cz, -cZ * st], -1),
        np.stack([sZ * ct * cz + cZ * sz, -sZ * ct * sz + cZ * cz, -sZ * st], -1),
        np.stack([st * cz, -st * sz, ct], -1)], -2)


def to_geodetic(t_ns: np.ndarray, r_km: np.ndarray, frame: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Inertial position (n, 3) km -> WGS84 lat, lon (deg), alt (m)."""
    r = np.asarray(r_km, dtype=np.float64)
    if frame != "TEME":
        r = np.einsum("nij,nj->ni", _precession(t_ns), r)
    g = gmst(t_ns)
    x = np.cos(g) * r[:, 0] + np.sin(g) * r[:, 1]
    y = -np.sin(g) * r[:, 0] + np.cos(g) * r[:, 1]
    z = r[:, 2]
    a, f = 6378.137, 1 / 298.257223563
    e2 = f * (2 - f)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1 - e2))
    for _ in range(6):
        n = a / np.sqrt(1 - e2 * np.sin(lat) ** 2)
        h = p / np.cos(lat) - n
        lat = np.arctan2(z, p * (1 - e2 * n / (n + h)))
    n = a / np.sqrt(1 - e2 * np.sin(lat) ** 2)
    h = p / np.cos(lat) - n
    return np.rad2deg(lat), np.rad2deg(np.arctan2(y, x)), h * 1000


def _orbit_channels(name: str, t: np.ndarray, rv: np.ndarray, frame: str) -> Iterator[Channel]:
    p = f"sat.{_name(name)}"
    for j, (k, u) in enumerate((("x", "km"), ("y", "km"), ("z", "km"), ("vx", "km/s"), ("vy", "km/s"), ("vz", "km/s"))):
        if j < rv.shape[1]:
            yield Channel(f"{p}.{k}", u, t, rv[:, j].copy())
    lat, lon, alt = to_geodetic(t, rv[:, :3], frame)
    yield Channel(f"{p}.lat", "deg", t, lat)
    yield Channel(f"{p}.lon", "deg", t, lon)
    yield Channel(f"{p}.alt", "m", t, alt)


def looks_like_oem(head: bytes) -> bool:
    return head.lstrip().startswith(b"CCSDS_OEM_VERS")


def parse_oem(path: str) -> Iterator[Channel]:
    """CCSDS 502.0-B OEM, KVN: META blocks (OBJECT_NAME, REF_FRAME, TIME_SYSTEM) + `epoch x y z vx vy vz` lines."""
    segs: dict[tuple[str, str], tuple[list[int], list[list[float]]]] = {}
    meta: dict[str, str] = {}
    in_meta = in_cov = False
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            s = ln.strip()
            if not s or s.startswith("COMMENT"):
                continue
            if s in ("META_START", "META_STOP"):
                in_meta = s == "META_START"
                if in_meta:
                    meta = {}
                continue
            if s in ("COVARIANCE_START", "COVARIANCE_STOP"):
                in_cov = s == "COVARIANCE_START"
                continue
            if in_meta:
                k, _, v = s.partition("=")
                meta[k.strip()] = v.strip()
                continue
            if in_cov or "=" in s or not meta:
                continue
            parts = s.split()
            if len(parts) < 7:
                continue
            frame = meta.get("REF_FRAME", "EME2000").upper()
            if frame not in _OEM_FRAMES:
                raise ValueError(f"OEM frame {frame} not supported (EME2000/J2000/GCRF/ICRF/TEME)")
            if meta.get("TIME_SYSTEM", "UTC").upper() != "UTC":
                raise ValueError(f"OEM time system {meta['TIME_SYSTEM']} not supported (UTC)")
            ts, rows = segs.setdefault((meta.get("OBJECT_NAME", "object"), frame), ([], []))
            ts.append(_utc_ns(parts[0]))
            rows.append([float(x) for x in parts[1:7]])
    if not segs:
        raise ValueError("no ephemeris lines in this OEM")
    for (name, frame), (ts, rows) in segs.items():
        t = np.asarray(ts, dtype=np.int64)
        order = np.argsort(t, kind="stable")
        yield from _orbit_channels(name, t[order], np.asarray(rows)[order], frame)


def _tle_ok(line: str) -> bool:
    """Modulo-10 checksum: digits count, '-' counts 1."""
    if len(line) < 69 or not line[68].isdigit():
        return False
    return sum(int(c) if c.isdigit() else c == "-" for c in line[:68]) % 10 == int(line[68])


def read_tles(path: str) -> list[tuple[str, str, str]]:
    lines = [ln.rstrip() for ln in open(path, encoding="utf-8", errors="replace") if ln.strip()]
    out = []
    for i in range(len(lines) - 1):
        l1, l2 = lines[i], lines[i + 1]
        if l1.startswith("1 ") and l2.startswith("2 ") and l1[2:7] == l2[2:7]:
            if not (_tle_ok(l1) and _tle_ok(l2)):
                raise ValueError(f"TLE checksum failed for catalog number {l1[2:7].strip()}")
            name = lines[i - 1].removeprefix("0 ").strip() if i and lines[i - 1][:2] not in ("1 ", "2 ") else l1[2:7]
            out.append((name, l1, l2))
    return out


def looks_like_tle(head: bytes) -> bool:
    lines = [ln.strip() for ln in head.decode("ascii", "replace").splitlines() if ln.strip()]
    return any(a.startswith("1 ") and b.startswith("2 ") and _tle_ok(a) and _tle_ok(b)
               for a, b in zip(lines, lines[1:], strict=False))


def parse_tle(path: str) -> Iterator[Channel]:
    """Two-line element sets -> SGP4 (Vallado) positions every 30 s for one day from the earliest epoch, TEME."""
    from sgp4.api import Satrec

    sats = [(n, Satrec.twoline2rv(a, b)) for n, a, b in read_tles(path)]
    if not sats:
        raise ValueError("no valid two-line element sets in this file")
    t0 = min(int((s.jdsatepoch - 2440587.5 + s.jdsatepochF) * 86400) for _, s in sats)  # unix s, earliest epoch
    t_s = np.arange(t0, t0 + TLE_WINDOW_S + 1, TLE_STEP_S, dtype=np.float64)
    jd = t_s / 86400.0 + 2440587.5
    jd_i, jd_f = np.floor(jd), jd - np.floor(jd)
    seen: dict[str, int] = {}
    for name, s in sats:
        err, r, v = s.sgp4_array(jd_i, jd_f)
        ok = err == 0
        if not ok.any():
            continue
        key = _name(name)
        seen[key] = seen.get(key, 0) + 1
        label = name if seen[key] == 1 else f"{name} {s.satnum}"
        t_ns = (t_s[ok] * 1e9).astype(np.int64)
        yield from _orbit_channels(label, t_ns, np.hstack([r[ok], v[ok]]), "TEME")


def space_metadata(path: str, fmt: str) -> dict:
    if fmt == "tle":
        sats = read_tles(path)
        return {"utc_offset_ns": 0, "events": [], "info": {"objects": ", ".join(n for n, _, _ in sats)[:300],
                                                            "propagator": "SGP4 (sgp4 / Vallado)"}}
    info: dict[str, str] = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            k, _, v = ln.partition("=")
            k = k.strip()
            if k in ("CCSDS_OEM_VERS", "ORIGINATOR", "OBJECT_NAME", "OBJECT_ID", "REF_FRAME", "CREATION_DATE"):
                info.setdefault(k.lower(), v.strip()[:120])
            if k == "META_STOP":
                break
    return {"utc_offset_ns": 0, "events": [], "info": info}

