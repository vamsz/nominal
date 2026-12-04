"""Geo tracks from any run (recorded or live): vehicle position from PX4 / MAVLink, every ADS-B aircraft, and any
pushed feed that has `<prefix>.lat` + `<prefix>.lon`. Feeds the map, synced to the plots by time."""

import uuid

import numpy as np
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .access import _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Channel, Run

router = APIRouter()

# One position source per vehicle, best first: fused estimate beats raw GPS.
VEHICLE_SOURCES = (
    "vehicle_global_position", "vehicle_gps_position", "sensor_gps", "GLOBAL_POSITION_INT",
    "GPS_RAW_INT", "POS", "AHR2", "GPS", "navigation.position", "GGA", "RMC", "GNS", "GLL", "GNSS", "sonar", "gps",
    "sensor",
)  # PX4·MAVLink·ArduPilot DataFlash (EKF POS, AHRS, raw GPS)·NMEA·N2K·XTF·GoPro·0601
LAT = ("lat", "latitude", "latitude_deg", "lat_deg", "Lat")
LON = ("lon", "longitude", "longitude_deg", "lon_deg", "Lng")
ALT = ("alt", "alt_m", "altitude_msl_m", "geo_alt", "baro_alt", "altitude", "Alt")


def find_sources(names: list[str]) -> list[tuple[str, str, str, str | None]]:
    """→ [(prefix, lat, lon, alt|None)] channel names: the vehicle (best source) + every other lat/lon pair."""
    by_prefix: dict[str, dict[str, str]] = {}
    for n in names:
        prefix, _, field = n.rpartition(".")
        if prefix:
            by_prefix.setdefault(prefix, {})[field] = n
    found = []
    for prefix, fields in by_prefix.items():
        lat = next((fields[k] for k in LAT if k in fields), None)
        lon = next((fields[k] for k in LON if k in fields), None)
        if lat and lon:
            found.append((prefix, lat, lon, next((fields[k] for k in ALT if k in fields), None)))
    vehicle = [s for s in found if s[0] in VEHICLE_SOURCES]
    vehicle.sort(key=lambda s: VEHICLE_SOURCES.index(s[0]))
    others = [s for s in found if s[0] not in VEHICLE_SOURCES and not s[0].startswith(
        ("estimator_", "home_position", "position_setpoint", "frame_center", "target",  # footprints, not vehicles
         "CMD", "TERR", "ORGN", "HOME_POSITION", "TERRAIN_REPORT"))]  # ArduPilot waypoints, terrain, EKF origin
    return vehicle + others


def _scale(v: np.ndarray, unit: str, kind: str) -> np.ndarray:
    if kind == "deg" and (unit == "degE7" or np.nanmax(np.abs(v)) > 180):
        return v * 1e-7  # MAVLink / older PX4 integer degrees
    if kind == "alt" and unit == "mm":
        return v / 1000
    return v


def build_track(run_id: uuid.UUID, lat: Channel, lon: Channel, alt: Channel | None, t_from_ns: int | None,
                max_points: int) -> dict | None:
    t, la = storage.fetch_channel(run_id, lat.id)
    t2, lo = storage.fetch_channel(run_id, lon.id)
    if not len(t) or len(t2) != len(t):
        return None
    la, lo = _scale(la, lat.unit, "deg"), _scale(lo, lon.unit, "deg")
    # no fix = within ~1 km of 0,0 (autopilots report EKF noise there before GPS lock; nobody tests at Null Island)
    ok = (np.isfinite(la) & np.isfinite(lo) & ~((np.abs(la) < 0.01) & (np.abs(lo) < 0.01))
          & (np.abs(la) <= 90) & (np.abs(lo) <= 180))
    if t_from_ns is not None:
        ok &= t >= t_from_ns
    if not ok.any():
        return None  # no fix (e.g. indoors on the bench)
    t, la, lo = t[ok], la[ok], lo[ok]
    al = np.zeros(len(t))
    if alt is not None:
        ta, av = storage.fetch_channel(run_id, alt.id)
        if len(ta):
            al = np.interp(t, ta, _scale(av, alt.unit, "alt"))
    if len(t) > max_points:
        idx = np.unique(np.linspace(0, len(t) - 1, max_points).astype(int))
        t, la, lo, al = t[idx], la[idx], lo[idx], al[idx]
    return {"t_ns": t, "lat": la, "lon": lo, "alt": al}


@router.get("/runs/{run_id}/tracks")
def run_tracks(run_id: uuid.UUID, window_s: float | None = Query(None, gt=0, le=86400),
               max_points: int = Query(2000, ge=10, le=20000), c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Position tracks; t in seconds relative to run start. window_s = only the last N seconds (live map polling)."""
    r: Run = _run(db, c, run_id)[0]
    if r.t_start_ns is None:
        return {"t_start": None, "tracks": []}
    chans = {ch.name: ch for ch in db.scalars(select(Channel).where(Channel.run_id == r.id))}
    t_from = r.t_end_ns - int(window_s * 1e9) if window_s else None
    out = []
    for prefix, lat, lon, alt in find_sources(list(chans)):
        is_vehicle = prefix in VEHICLE_SOURCES
        if is_vehicle and any(t["kind"] == "vehicle" for t in out):
            continue  # one track per vehicle: the best source with a fix wins
        tr = build_track(r.id, chans[lat], chans[lon], chans.get(alt) if alt else None, t_from, max_points)
        if tr is None:
            continue
        kind = ("vehicle" if is_vehicle else "aircraft" if prefix.startswith("adsb.")
                else "vessel" if prefix.startswith("ais.") else "satellite" if prefix.startswith("sat.") else "feed")
        if kind in ("aircraft", "satellite"):
            name = prefix.split(".", 1)[1]  # ADS-B receiver feeds key by ICAO: callsign from MSG,1 when known
            cs = (r.meta or {}).get("aircraft", {}).get(name, {}).get("callsign")
            name = f"{cs} ({name})" if kind == "aircraft" and cs else name
        elif kind == "vessel":  # AIS: MMSI → ship name from static reports when known
            mmsi = prefix.removeprefix("ais.")
            name = ((r.meta or {}).get("vessels", {}).get(mmsi, {}).get("name") or f"MMSI {mmsi}")
        else:
            name = r.name if kind == "vehicle" else prefix
        out.append({"id": prefix, "name": name, "kind": kind, "source": prefix,
                    "t": ((tr["t_ns"] - r.t_start_ns) / 1e9).round(3).tolist(),
                    "lat": tr["lat"].round(7).tolist(), "lon": tr["lon"].round(7).tolist(),
                    "alt": tr["alt"].round(2).tolist()})
    return {"t_start": r.t_start_ns / 1e9, "status": r.status, "tracks": out, "footprints": footprints(r, chans)}


def footprints(r: Run, chans: dict[str, Channel], limit: int = 200) -> list[dict]:
    """STANAG 4609 / MISB 0601 sensor footprint per metadata time: platform, frame centre, the 4 image corners."""
    need = ["frame_center.lat", "frame_center.lon", "sensor.lat", "sensor.lon"]
    if not all(n in chans for n in need):
        return []
    data = {n: storage.fetch_channel(r.id, ch.id) for n, ch in chans.items()
            if n.split(".")[0] in ("frame_center", "sensor") or n.startswith("corner")}
    t = data["frame_center.lat"][0]
    at = {n: np.interp(t, tv[0], tv[1]) if len(tv[0]) else None for n, tv in data.items()}
    out = []
    for i in range(min(len(t), limit)):
        corners = []
        for k in range(1, 5):
            dla, dlo = at.get(f"corner{k}.dlat"), at.get(f"corner{k}.dlon")
            if dla is not None and dlo is not None:
                corners.append([round(float(at["frame_center.lat"][i] + dla[i]), 7),
                                round(float(at["frame_center.lon"][i] + dlo[i]), 7)])
        alt = at.get("sensor.alt")
        fc_alt = at.get("frame_center.alt")
        out.append({"t": round((int(t[i]) - r.t_start_ns) / 1e9, 3),
                    "platform": [float(at["sensor.lat"][i]), float(at["sensor.lon"][i]),
                                 float(alt[i]) if alt is not None else 0.0],
                    "center": [float(at["frame_center.lat"][i]), float(at["frame_center.lon"][i]),
                               float(fc_alt[i]) if fc_alt is not None else 0.0],
                    "corners": corners if len(corners) == 4 else []})
    return out
