"""Maritime Suite: vessel records, maintenance scheduler, nav drift, dive profile, acoustic PSD,
endurance/battery, comms quality, sonar waterfall, weather overlay, planned-route XTE, and sea-trial certification.
"""

from __future__ import annotations

import html
import math
import os
import tempfile
import uuid
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import analyst, maritime_parsers, storage, tracks
from .access import _can_write, _deny_external_org, _readable_programs, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Asset, CheckResult, Limit, Run, SeaTrialReport, TestPoint, User, VesselLog, VesselProfile

router = APIRouter()

MARITIME_KINDS = {"vessel", "uuv", "usv", "auv"}
EARTH_R = 6_371_000.0


# ---------- Pydantic schemas ----------

class VesselProfileIn(BaseModel):
    imo: str = Field("", max_length=32)
    mmsi: str = Field("", max_length=32)
    callsign: str = Field("", max_length=32)
    hull_class: str = Field("", max_length=100)
    max_depth_m: float | None = Field(None, ge=0, le=12000)
    baseline_hours: float = Field(0.0, ge=0, le=1_000_000)
    service_interval_hours: float = Field(250.0, gt=0, le=100_000)
    last_service_hours: float = Field(0.0, ge=0, le=1_000_000)
    last_service_at: datetime | None = None
    config_summary: str = Field("", max_length=5000)
    status: Literal["active", "maintenance", "drydock", "decommissioned"] = "active"


class VesselLogIn(BaseModel):
    kind: Literal["fault", "maintenance", "inspection", "modification", "sea_trial"]
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    title: str = Field(min_length=1, max_length=300)
    detail: str = Field("", max_length=5000)
    hours_at_event: float | None = Field(None, ge=0)
    run_id: uuid.UUID | None = None
    reset_service_hours: bool = False


class WeatherIn(BaseModel):
    wind_speed_kn: float | None = Field(None, ge=0, le=200)
    wind_dir_deg: float | None = Field(None, ge=0, le=360)
    wave_height_m: float | None = Field(None, ge=0, le=50)
    current_kn: float | None = Field(None, ge=0, le=30)
    sea_state: int | None = Field(None, ge=0, le=9)
    water_temp_c: float | None = Field(None, ge=-5, le=50)
    air_temp_c: float | None = Field(None, ge=-60, le=60)
    pressure_hpa: float | None = Field(None, ge=800, le=1100)
    source: str = Field("manual", max_length=100)
    notes: str = Field("", max_length=2000)


class PlannedRouteIn(BaseModel):
    name: str = Field("Planned mission", max_length=200)
    waypoints: list[list[float]] = Field(min_length=2, max_length=2000)


class ValidateIn(BaseModel):
    max_nav_drift_m: float | None = Field(None, gt=0)
    max_comms_drop_pct: float = Field(10.0, ge=0, le=100)
    notes: str = Field("", max_length=2000)


# ---------- shared helpers ----------

def _asset_in_org(db: Session, c: Ctx, asset_id: uuid.UUID) -> Asset:
    a = db.scalar(select(Asset).where(Asset.id == asset_id, Asset.org_id == c.org.id))
    if a is None:
        raise HTTPException(404, "asset not found")
    return a


def _can_write_org(c: Ctx):
    if not ({"org_admin", "program_lead", "test_engineer"} & c.roles):
        raise HTTPException(403, "only org admins, program leads, and test engineers can modify vessel records")


def _chans(db: Session, run_id: uuid.UUID) -> dict[str, tuple]:
    from .models import Channel

    return {ch.name: ch for ch in db.scalars(select(Channel).where(Channel.run_id == run_id))}


def _fetch(run: Run, ch) -> tuple[np.ndarray, np.ndarray]:
    t_ns, v = storage.fetch_channel(run.id, ch.id)
    t0 = run.t_start_ns if run.t_start_ns is not None else (int(t_ns[0]) if len(t_ns) else 0)
    return (t_ns - t0) / 1e9, v


def _pick_first(chans: dict, *names: str):
    for n in names:
        if n in chans and chans[n].sample_count > 0:
            return chans[n]
    return None


def _enu_from_ll(lat: np.ndarray, lon: np.ndarray, lat0: float | None = None,
                 lon0: float | None = None) -> tuple[np.ndarray, np.ndarray]:
    la0 = float(lat[0]) if lat0 is None else lat0
    lo0 = float(lon[0]) if lon0 is None else lon0
    r_lat = 111_132.92 - 559.82 * math.cos(2 * math.radians(la0))
    r_lon = 111_412.84 * math.cos(math.radians(la0))
    return (lon - lo0) * r_lon, (lat - la0) * r_lat


def _thin_pair(t: np.ndarray, v: np.ndarray, n: int = 400) -> dict:
    if len(t) > n:
        idx = np.unique(np.linspace(0, len(t) - 1, n).astype(int))
        t, v = t[idx], v[idx]
    return {"t": np.round(t, 3).tolist(), "v": np.round(v, 5).tolist()}


def _vessel_vibration_trend(db: Session, runs: list[Run]) -> dict:
    """Compute per-run vibration/IMU RMS across a vessel's ready runs and linear slope."""
    from .models import Channel

    pts = []
    vib_names = ("VIBRATION.vibration_z", "VIBRATION.vibration_x", "sensor_combined.accelerometer_m_s2[2]",
                 "RAW_IMU.zacc", "sonar.ch0.rms")
    for r in sorted(runs, key=lambda x: x.created_at):
        chans = {c.name: c for c in db.scalars(select(Channel).where(Channel.run_id == r.id))}
        ch = next((chans[n] for n in vib_names if n in chans and chans[n].sample_count >= 4), None)
        if ch is None:
            continue
        _, v = storage.fetch_channel(r.id, ch.id)
        rms = float(np.sqrt(np.mean((v - np.mean(v)) ** 2)))
        pts.append({"run_id": str(r.id), "run_name": r.name, "at": r.created_at.isoformat(),
                    "channel": ch.name, "rms": round(rms, 5)})
    slope = None
    if len(pts) >= 2:
        y = np.array([p["rms"] for p in pts], dtype=np.float64)
        x = np.arange(len(y), dtype=np.float64)
        slope = round(float(np.polyfit(x, y, 1)[0]), 6)
    return {"points": pts, "slope_per_run": slope}


def _vessel_summary(db: Session, asset: Asset, prof: VesselProfile | None, pids: list[uuid.UUID]) -> dict:
    runs = list(db.scalars(select(Run).where(Run.asset_id == asset.id, Run.program_id.in_(pids),
                                             Run.status == "ready").order_by(Run.created_at.desc())))
    run_hours = sum((r.t_end_ns - r.t_start_ns) / 3.6e12 for r in runs
                    if r.t_start_ns is not None and r.t_end_ns is not None and r.t_end_ns >= r.t_start_ns)
    base_h = prof.baseline_hours if prof else 0.0
    total_hours = base_h + run_hours
    interval = prof.service_interval_hours if prof else 250.0
    last_svc_h = prof.last_service_hours if prof else 0.0
    since_svc = max(0.0, total_hours - last_svc_h)
    due_in = interval - since_svc
    logs = list(db.scalars(select(VesselLog).where(VesselLog.asset_id == asset.id)))
    open_faults = sum(1 for lg in logs if lg.kind == "fault" and lg.resolved_at is None)
    latest_trial = None
    if runs:
        rep = db.scalar(select(SeaTrialReport).where(SeaTrialReport.run_id == runs[0].id))
        if rep:
            latest_trial = {"run_id": str(runs[0].id), "run_name": runs[0].name, "verdict": rep.verdict,
                            "certified_at": rep.certified_at}
    vib = _vessel_vibration_trend(db, runs[:20])
    return {
        "asset": {"id": asset.id, "name": asset.name, "kind": asset.kind, "serial": asset.serial,
                  "created_at": asset.created_at},
        "profile": {
            "imo": prof.imo if prof else "",
            "mmsi": prof.mmsi if prof else "",
            "callsign": prof.callsign if prof else "",
            "hull_class": prof.hull_class if prof else "",
            "max_depth_m": prof.max_depth_m if prof else None,
            "baseline_hours": round(base_h, 2),
            "service_interval_hours": interval,
            "last_service_hours": round(last_svc_h, 2),
            "last_service_at": prof.last_service_at if prof else None,
            "config_summary": prof.config_summary if prof else "",
            "status": prof.status if prof else "active",
        },
        "running_hours": round(total_hours, 2),
        "run_hours": round(run_hours, 2),
        "run_count": len(runs),
        "hours_since_service": round(since_svc, 2),
        "next_maintenance_due_hours": round(max(0.0, due_in), 2),
        "maintenance_overdue": due_in <= 0,
        "open_faults": open_faults,
        "latest_sea_trial": latest_trial,
        "vibration_trend": vib,
    }


# ---------- Vessel Record & Maintenance Scheduler ----------

@router.get("/maritime/vessels")
def list_vessels(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    _deny_external_org(c)
    pids = _readable_programs(db, c)
    assets = list(db.scalars(select(Asset).where(Asset.org_id == c.org.id).order_by(Asset.name)))
    profs = {p.asset_id: p for p in db.scalars(select(VesselProfile).where(VesselProfile.org_id == c.org.id))}
    out = []
    for a in assets:
        if a.kind in MARITIME_KINDS or a.id in profs:
            out.append(_vessel_summary(db, a, profs.get(a.id), pids))
    return out


@router.get("/assets/{asset_id}/vessel")
def get_vessel(asset_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    _deny_external_org(c)
    a = _asset_in_org(db, c, asset_id)
    prof = db.scalar(select(VesselProfile).where(VesselProfile.asset_id == a.id))
    pids = _readable_programs(db, c)
    return _vessel_summary(db, a, prof, pids)


@router.put("/assets/{asset_id}/vessel")
def upsert_vessel(asset_id: uuid.UUID, body: VesselProfileIn, c: Ctx = Depends(ctx),
                  db: Session = Depends(get_db)):
    _can_write_org(c)
    a = _asset_in_org(db, c, asset_id)
    prof = db.scalar(select(VesselProfile).where(VesselProfile.asset_id == a.id))
    if prof is None:
        prof = VesselProfile(org_id=c.org.id, asset_id=a.id)
        db.add(prof)
    for k, v in body.model_dump().items():
        setattr(prof, k, v)
    prof.updated_at = datetime.now(UTC)
    c.audit(db, "vessel.profile.update", "asset", a.id, status=body.status, hull_class=body.hull_class)
    db.commit()
    pids = _readable_programs(db, c)
    return _vessel_summary(db, a, prof, pids)


@router.get("/assets/{asset_id}/vessel/logs")
def list_vessel_logs(asset_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    _deny_external_org(c)
    a = _asset_in_org(db, c, asset_id)
    rows = list(db.scalars(select(VesselLog).where(VesselLog.asset_id == a.id)
                           .order_by(VesselLog.created_at.desc())))
    uids = {r.created_by for r in rows} | {r.resolved_by for r in rows if r.resolved_by}
    users = {u.id: u.email for u in db.scalars(select(User).where(User.id.in_(uids)))} if uids else {}
    return [{
        "id": r.id, "asset_id": r.asset_id, "kind": r.kind, "severity": r.severity,
        "title": r.title, "detail": r.detail, "hours_at_event": r.hours_at_event,
        "run_id": r.run_id, "resolved_at": r.resolved_at,
        "resolved_by": users.get(r.resolved_by) if r.resolved_by else None,
        "created_by": users.get(r.created_by, ""), "created_at": r.created_at,
    } for r in rows]


@router.post("/assets/{asset_id}/vessel/logs", status_code=201)
def create_vessel_log(asset_id: uuid.UUID, body: VesselLogIn, c: Ctx = Depends(ctx),
                      db: Session = Depends(get_db)):
    _can_write_org(c)
    a = _asset_in_org(db, c, asset_id)
    if body.run_id is not None:
        _run(db, c, body.run_id)
    pids = _readable_programs(db, c)
    prof = db.scalar(select(VesselProfile).where(VesselProfile.asset_id == a.id))
    summary = _vessel_summary(db, a, prof, pids)
    hrs = body.hours_at_event if body.hours_at_event is not None else summary["running_hours"]
    lg = VesselLog(
        org_id=c.org.id, asset_id=a.id, kind=body.kind, severity=body.severity,
        title=body.title, detail=body.detail, hours_at_event=hrs,
        run_id=body.run_id, created_by=c.user.id,
    )
    db.add(lg)
    if body.kind == "maintenance" and body.reset_service_hours:
        if prof is None:
            prof = VesselProfile(org_id=c.org.id, asset_id=a.id)
            db.add(prof)
        prof.last_service_hours = summary["running_hours"]
        prof.last_service_at = datetime.now(UTC)
        prof.updated_at = datetime.now(UTC)
    db.flush()
    c.audit(db, "vessel.log.create", "vessel_log", lg.id, asset_id=str(a.id), kind=body.kind, title=body.title)
    db.commit()
    return {
        "id": lg.id, "asset_id": lg.asset_id, "kind": lg.kind, "severity": lg.severity,
        "title": lg.title, "detail": lg.detail, "hours_at_event": lg.hours_at_event,
        "run_id": lg.run_id, "resolved_at": lg.resolved_at, "created_at": lg.created_at,
    }


@router.patch("/vessel-logs/{log_id}/resolve")
def resolve_vessel_log(log_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    _can_write_org(c)
    lg = db.scalar(select(VesselLog).where(VesselLog.id == log_id, VesselLog.org_id == c.org.id))
    if lg is None:
        raise HTTPException(404, "vessel log not found")
    lg.resolved_at = datetime.now(UTC)
    lg.resolved_by = c.user.id
    c.audit(db, "vessel.log.resolve", "vessel_log", lg.id, asset_id=str(lg.asset_id))
    db.commit()
    return {"id": lg.id, "resolved_at": lg.resolved_at}


# ---------- 1. Nav Drift Analyzer ----------

def compute_nav_drift(db: Session, run: Run) -> dict:
    chans = _chans(db, run.id)
    lat_c = _pick_first(chans, "GGA.lat", "RMC.lat", "GNS.lat", "GLL.lat", "GNSS.lat",
                        "GLOBAL_POSITION_INT.lat", "GPS_RAW_INT.lat", "vehicle_gps_position.lat", "sonar.lat")
    lon_c = _pick_first(chans, "GGA.lon", "RMC.lon", "GNS.lon", "GLL.lon", "GNSS.lon",
                        "GLOBAL_POSITION_INT.lon", "GPS_RAW_INT.lon", "vehicle_gps_position.lon", "sonar.lon")
    if lat_c is None or lon_c is None:
        return {"available": False, "reason": "no GPS lat/lon channels in run"}
    t_lat, la = _fetch(run, lat_c)
    t_lon, lo = _fetch(run, lon_c)
    if len(t_lat) < 2 or len(t_lat) != len(t_lon):
        return {"available": False, "reason": "insufficient GPS samples"}
    la = tracks._scale(la, lat_c.unit, "deg")
    lo = tracks._scale(lo, lon_c.unit, "deg")
    ok = np.isfinite(la) & np.isfinite(lo) & ~((la == 0) & (lo == 0)) & (np.abs(la) <= 90) & (np.abs(lo) <= 180)
    if ok.sum() < 2:
        return {"available": False, "reason": "no valid GPS fix in run"}
    t_gps, la, lo = t_lat[ok], la[ok], lo[ok]
    e_gps, n_gps = _enu_from_ll(la, lo)

    hdg_c = _pick_first(chans, "HDT.heading_deg", "N2K.heading_deg", "N2K.heading_true_deg", "sonar.heading_deg",
                        "VFR_HUD.heading", "RMC.cog_deg", "VTG.cog_deg", "N2K.cog_deg", "ATTITUDE.yaw",
                        "vehicle_attitude.yaw_deg")
    spd_c = _pick_first(chans, "VHW.water_speed_kn", "N2K.water_speed_m_s", "N2K.sog_m_s", "RMC.sog_kn",
                        "VTG.sog_kn", "VFR_HUD.groundspeed", "sonar.speed", "vehicle_gps_position.vel_m_s")
    if hdg_c is None:
        return {"available": False, "reason": "no heading/course channel for dead-reckoning"}

    t_h, h_raw = _fetch(run, hdg_c)
    h_deg = np.degrees(h_raw) if hdg_c.unit == "rad" else h_raw
    # Unwrap heading via sin/cos interpolation so 359° -> 1° never averages to 180°
    h_rad = np.radians(h_deg)
    sin_h = np.interp(t_gps, t_h, np.sin(h_rad))
    cos_h = np.interp(t_gps, t_h, np.cos(h_rad))
    psi = np.arctan2(sin_h, cos_h)

    if spd_c is not None:
        t_s, s_raw = _fetch(run, spd_c)
        s_ms = s_raw * 0.514444 if spd_c.unit == "kn" else s_raw
        spd_on_gps = np.interp(t_gps, t_s, s_ms)
        spd_src = spd_c.name
    else:
        dt_g = np.maximum(np.diff(t_gps), 1e-6)
        ds_g = np.hypot(np.diff(e_gps), np.diff(n_gps))
        spd_on_gps = np.concatenate([[ds_g[0] / dt_g[0]], ds_g / dt_g])
        spd_src = "gps_derived"

    dt = np.diff(t_gps)
    v_mid = 0.5 * (spd_on_gps[:-1] + spd_on_gps[1:])
    psi_mid = np.arctan2(0.5 * (np.sin(psi[:-1]) + np.sin(psi[1:])),
                         0.5 * (np.cos(psi[:-1]) + np.cos(psi[1:])))
    e_dr = np.concatenate([[0.0], np.cumsum(v_mid * np.sin(psi_mid) * dt)])
    n_dr = np.concatenate([[0.0], np.cumsum(v_mid * np.cos(psi_mid) * dt)])

    drift = np.hypot(e_gps - e_dr, n_gps - n_dr)
    track_dist = float(np.sum(np.hypot(np.diff(e_gps), np.diff(n_gps))))
    max_d = float(np.max(drift))
    idx = np.unique(np.linspace(0, len(t_gps) - 1, min(len(t_gps), 400)).astype(int))
    return {
        "available": True,
        "gps_source": lat_c.name,
        "heading_source": hdg_c.name,
        "speed_source": spd_src,
        "samples": int(len(drift)),
        "track_distance_m": round(track_dist, 2),
        "cep50_m": round(float(np.percentile(drift, 50)), 3),
        "cep95_m": round(float(np.percentile(drift, 95)), 3),
        "max_drift_m": round(max_d, 3),
        "mean_drift_m": round(float(np.mean(drift)), 3),
        "drift_pct": round(100.0 * max_d / track_dist, 3) if track_dist > 1.0 else 0.0,
        "series": {
            "t": np.round(t_gps[idx], 3).tolist(),
            "drift_m": np.round(drift[idx], 3).tolist(),
            "gps_east_m": np.round(e_gps[idx], 2).tolist(),
            "gps_north_m": np.round(n_gps[idx], 2).tolist(),
            "dr_east_m": np.round(e_dr[idx], 2).tolist(),
            "dr_north_m": np.round(n_dr[idx], 2).tolist(),
        },
    }


@router.get("/runs/{run_id}/maritime/nav-drift")
def nav_drift(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_nav_drift(db, r)


# ---------- 2. Dive Profile Analyzer ----------

def compute_dives(db: Session, run: Run) -> dict:
    chans = _chans(db, run.id)
    depth_c = _pick_first(chans, "cnv.depth_m", "DPT.depth_m", "DBT.depth_m", "N2K.depth_m", "sonar.sensor_depth_m")
    src_kind = "depth"
    if depth_c is None:
        depth_c = _pick_first(chans, "VFR_HUD.alt", "AHRS2.altitude")
        if depth_c is not None:
            src_kind = "neg_alt"
    if depth_c is None:
        depth_c = _pick_first(chans, "cnv.pressure_db", "SCALED_PRESSURE.press_abs")
        if depth_c is not None:
            src_kind = "pressure"
    if depth_c is None:
        return {"available": False, "reason": "no depth or pressure channel in run"}

    t, raw = _fetch(run, depth_c)
    if len(t) < 2:
        return {"available": False, "reason": "too few depth samples"}

    if src_kind == "neg_alt":
        depth = np.maximum(0.0, -raw)
    elif src_kind == "pressure":
        if depth_c.unit == "dbar":
            depth = raw * 0.992
        else:  # hPa absolute pressure: subtract surface baseline (~1013 hPa)
            p_surf = float(np.percentile(raw, 5))
            depth = np.maximum(0.0, (raw - p_surf) / 100.8)
    else:
        depth = np.maximum(0.0, raw)

    # Smooth vertical velocity
    dt = np.diff(t)
    vz = np.zeros_like(depth)
    if len(t) > 1:
        safe_dt = np.where(dt > 1e-6, dt, 1.0)
        vz[1:] = np.diff(depth) / safe_dt
        vz[0] = vz[1]

    pitch_c = _pick_first(chans, "ATTITUDE.pitch", "N2K.pitch_deg", "sonar.pitch_deg", "vehicle_attitude.pitch_deg")
    roll_c = _pick_first(chans, "ATTITUDE.roll", "N2K.roll_deg", "sonar.roll_deg", "vehicle_attitude.roll_deg")
    pt, pv = (_fetch(run, pitch_c) if pitch_c else (None, None))
    rt, rv = (_fetch(run, roll_c) if roll_c else (None, None))
    if pv is not None and pitch_c.unit == "rad":
        pv = np.degrees(pv)
    if rv is not None and roll_c.unit == "rad":
        rv = np.degrees(rv)

    d_min, d_max = float(depth.min()), float(depth.max())
    d_range = d_max - d_min
    thresh = d_min + max(0.2, 0.1 * d_range) if d_range > 0.05 else d_min - 0.1
    submerged = depth >= thresh if d_max > 0 else np.zeros(len(depth), dtype=bool)

    # Segment contiguous submerged intervals
    dives: list[dict] = []
    i = 0
    while i < len(depth):
        if not submerged[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(depth) and submerged[j + 1]:
            j += 1
        seg_t, seg_d = t[i : j + 1], depth[i : j + 1]
        if len(seg_d) >= 2:
            pk_idx = int(np.argmax(seg_d))
            pk_d = float(seg_d[pk_idx])
            dur = float(seg_t[-1] - seg_t[0])
            desc_dt = float(seg_t[pk_idx] - seg_t[0])
            asc_dt = float(seg_t[-1] - seg_t[pk_idx])
            desc_rate = float((pk_d - seg_d[0]) / desc_dt) if desc_dt > 0 else 0.0
            asc_rate = float((pk_d - seg_d[-1]) / asc_dt) if asc_dt > 0 else 0.0
            bottom_mask = seg_d >= (d_min + 0.85 * (pk_d - d_min))
            bottom_s = float(np.sum(np.diff(seg_t)[bottom_mask[:-1]])) if bottom_mask.any() and len(seg_t) > 1 else 0.0

            p_rms = r_rms = None
            if pv is not None and len(pt):
                pm = (pt >= seg_t[0]) & (pt <= seg_t[-1])
                if pm.any():
                    p_rms = round(float(np.sqrt(np.mean(pv[pm] ** 2))), 3)
            if rv is not None and len(rt):
                rm = (rt >= seg_t[0]) & (rt <= seg_t[-1])
                if rm.any():
                    r_rms = round(float(np.sqrt(np.mean(rv[rm] ** 2))), 3)

            dives.append({
                "index": len(dives) + 1,
                "t_start_s": round(float(seg_t[0]), 2),
                "t_end_s": round(float(seg_t[-1]), 2),
                "duration_s": round(dur, 2),
                "max_depth_m": round(pk_d, 3),
                "min_depth_m": round(float(seg_d.min()), 3),
                "descent_rate_m_s": round(desc_rate, 3),
                "ascent_rate_m_s": round(asc_rate, 3),
                "bottom_duration_s": round(bottom_s, 2),
                "pitch_rms_deg": p_rms,
                "roll_rms_deg": r_rms,
            })
        i = j + 1

    return {
        "available": True,
        "channel": depth_c.name,
        "max_depth_m": round(d_max, 3),
        "min_depth_m": round(d_min, 3),
        "mean_depth_m": round(float(depth.mean()), 3),
        "dive_count": len(dives),
        "dives": dives,
        "series": {
            **_thin_pair(t, depth),
            "vz": _thin_pair(t, vz)["v"],
        },
    }


@router.get("/runs/{run_id}/maritime/dives")
def dive_profile(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_dives(db, r)


# ---------- 3. Acoustic Signature & Hull Vibration ----------

def compute_acoustic(db: Session, run: Run) -> dict:
    chans = _chans(db, run.id)
    candidates = [
        "VIBRATION.vibration_x", "VIBRATION.vibration_y", "VIBRATION.vibration_z",
        "sonar.ch0.rms", "sonar.ch1.rms", "sonar.ch0.peak", "sonar.ch1.peak",
        "sensor_combined.accelerometer_m_s2[2]", "RAW_IMU.xacc", "RAW_IMU.yacc", "RAW_IMU.zacc",
        "SCALED_IMU2.zacc",
    ]
    picked = [chans[n] for n in candidates if n in chans and chans[n].sample_count >= 16]
    if not picked:
        # fallback to any hydrophone / acoustic / accel channel
        picked = [
            ch for n, ch in sorted(chans.items())
            if ch.sample_count >= 16 and any(k in n.lower() for k in ("acoustic", "hydro", "sonar", "vib", "acc"))
        ][:4]
    if not picked:
        return {"available": False, "reason": "no vibration, IMU, or sonar acoustic channels with >= 16 samples"}

    primary = picked[0]
    t, v = _fetch(run, primary)
    spec = None
    try:
        spec = analyst.psd(t, v, nseg=512)
    except ValueError:
        spec = None

    # Compute full spectrum curve + summary per channel
    spectra = []
    for ch in picked[:4]:
        tc, vc = _fetch(run, ch)
        rms = float(np.sqrt(np.mean((vc - np.mean(vc)) ** 2)))
        s_info = None
        if len(tc) >= 16:
            dt = float(np.median(np.diff(tc)))
            if dt > 0:
                tu = np.arange(tc[0], tc[-1], dt)
                if len(tu) >= 16:
                    x = np.interp(tu, tc, vc)
                    x = x - x.mean()
                    n = min(512, len(x))
                    win = np.hanning(n)
                    segs = [x[i : i + n] * win for i in range(0, len(x) - n + 1, max(1, n // 2))]
                    p = np.mean([np.abs(np.fft.rfft(s)) ** 2 for s in segs], axis=0) / (win ** 2).sum() / (1 / dt)
                    p[1:-1] *= 2
                    p[0] = 0
                    freqs = np.fft.rfftfreq(n, dt)
                    peaks = [k for k in range(1, len(p) - 1) if p[k] >= p[k - 1] and p[k] >= p[k + 1]]
                    top = sorted(peaks, key=lambda k: p[k], reverse=True)[:5]
                    s_info = {
                        "channel": ch.name,
                        "unit": ch.unit,
                        "sample_rate_hz": round(1 / dt, 3),
                        "rms": round(rms, 5),
                        "peaks_hz": [{"hz": round(float(freqs[k]), 3), "power": float(p[k])} for k in top],
                        "f": np.round(freqs, 4).tolist(),
                        "p": p.tolist(),
                    }
        if s_info is None:
            s_info = {"channel": ch.name, "unit": ch.unit, "sample_rate_hz": None, "rms": round(rms, 5),
                      "peaks_hz": [], "f": [], "p": []}
        spectra.append(s_info)

    trend = None
    if run.asset_id:
        asset_runs = list(db.scalars(select(Run).where(Run.asset_id == run.asset_id, Run.org_id == run.org_id,
                                                       Run.status == "ready").order_by(Run.created_at)))
        if len(asset_runs) >= 2:
            trend = _vessel_vibration_trend(db, asset_runs)

    main_s = spectra[0]
    return {
        "available": True,
        "primary_channel": primary.name,
        "broadband_rms": main_s["rms"],
        "sample_rate_hz": main_s["sample_rate_hz"] or (spec["sample_rate_hz"] if spec else None),
        "dominant_hz": main_s["peaks_hz"][0]["hz"] if main_s["peaks_hz"] else None,
        "peaks_hz": main_s["peaks_hz"],
        "channels": spectra,
        "hull_vibration_trend": trend,
    }


@router.get("/runs/{run_id}/maritime/acoustic")
def acoustic_signature(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_acoustic(db, r)


# ---------- 4. Endurance & Battery ----------

def compute_endurance(db: Session, run: Run) -> dict:
    chans = _chans(db, run.id)
    volt_c = _pick_first(chans, "battery_status.voltage_v", "SYS_STATUS.voltage_battery", "N2K.alternator_v")
    curr_c = _pick_first(chans, "battery_status.current_a", "SYS_STATUS.current_battery",
                         "BATTERY_STATUS.current_battery")
    rem_c = _pick_first(chans, "BATTERY_STATUS.battery_remaining", "SYS_STATUS.battery_remaining",
                        "battery_status.remaining")
    mah_c = _pick_first(chans, "BATTERY_STATUS.current_consumed", "battery_status.discharged_mah")

    if volt_c is None and curr_c is None and rem_c is None:
        return {"available": False, "reason": "no battery voltage, current, or state-of-charge channels in run"}

    dur_s = (run.t_end_ns - run.t_start_ns) / 1e9 if (run.t_start_ns is not None and run.t_end_ns is not None) else 0.0
    dur_hr = dur_s / 3600.0

    v_start = v_end = v_min = v_max = v_mean = v_sag = None
    t_v = v_arr = None
    if volt_c is not None:
        t_v, v_raw = _fetch(run, volt_c)
        # Note: ArduSub bench tlog logs SYS_STATUS.voltage_battery in mV (e.g. 412 mV = 0.412 V on bench)
        v_arr = v_raw / 1000.0 if volt_c.unit == "mV" else v_raw
        if len(v_arr):
            v_start, v_end = float(v_arr[0]), float(v_arr[-1])
            v_min, v_max, v_mean = float(v_arr.min()), float(v_arr.max()), float(v_arr.mean())
            v_sag = round(v_max - v_min, 4)

    i_mean = energy_wh = None
    if curr_c is not None:
        t_i, i_raw = _fetch(run, curr_c)
        i_arr = i_raw / 100.0 if curr_c.unit == "cA" else i_raw
        i_arr = np.maximum(0.0, i_arr)
        if len(i_arr):
            i_mean = float(i_arr.mean())
            if v_arr is not None and len(t_v) >= 2 and len(t_i) >= 2:
                v_on_i = np.interp(t_i, t_v, v_arr)
                p_w = v_on_i * i_arr
                energy_wh = float(np.sum(0.5 * (p_w[1:] + p_w[:-1]) * np.diff(t_i)) / 3600.0)
            elif v_mean is not None:
                energy_wh = v_mean * i_mean * dur_hr

    rem_pct = None
    if rem_c is not None:
        _, r_arr = _fetch(run, rem_c)
        r_valid = r_arr[r_arr >= 0]
        if len(r_valid):
            val = float(r_valid[-1])
            rem_pct = val * 100.0 if rem_c.name == "battery_status.remaining" and val <= 1.0 else val

    consumed_mah = None
    if mah_c is not None:
        _, m_arr = _fetch(run, mah_c)
        if len(m_arr):
            consumed_mah = float(m_arr[-1] - m_arr[0])

    # Distance from GPS or speed
    dist_km = 0.0
    lat_c = _pick_first(chans, "GGA.lat", "RMC.lat", "GNSS.lat", "GLOBAL_POSITION_INT.lat",
                        "vehicle_gps_position.lat", "sonar.lat")
    lon_c = _pick_first(chans, "GGA.lon", "RMC.lon", "GNSS.lon", "GLOBAL_POSITION_INT.lon",
                        "vehicle_gps_position.lon", "sonar.lon")
    if lat_c and lon_c:
        _, la = _fetch(run, lat_c)
        _, lo = _fetch(run, lon_c)
        la, lo = tracks._scale(la, lat_c.unit, "deg"), tracks._scale(lo, lon_c.unit, "deg")
        ok = np.isfinite(la) & np.isfinite(lo) & ~((la == 0) & (lo == 0)) & (np.abs(la) <= 90) & (np.abs(lo) <= 180)
        if ok.sum() >= 2:
            e, n = _enu_from_ll(la[ok], lo[ok])
            dist_km = float(np.sum(np.hypot(np.diff(e), np.diff(n)))) / 1000.0
    if dist_km <= 0:
        spd_c = _pick_first(chans, "VFR_HUD.groundspeed", "N2K.sog_m_s", "RMC.sog_kn", "sonar.speed")
        if spd_c is not None:
            ts, sv = _fetch(run, spd_c)
            if len(ts) >= 2:
                sm = sv * 0.514444 if spd_c.unit == "kn" else sv
                dist_km = float(np.sum(0.5 * (sm[1:] + sm[:-1]) * np.diff(ts))) / 1000.0

    wh_per_km = round(energy_wh / dist_km, 3) if (energy_wh is not None and dist_km > 0.001) else None
    wh_per_hr = round(energy_wh / dur_hr, 3) if (energy_wh is not None and dur_hr > 0) else None
    rem_range_km = None
    if rem_pct is not None and rem_pct > 0 and dist_km > 0.001 and rem_pct < 100:
        # Extrapolate from fraction used if SOC dropped, else scale by Wh/km
        _, r_arr = _fetch(run, rem_c)
        r_valid = r_arr[r_arr >= 0]
        used_pct = float(r_valid[0] - r_valid[-1]) if len(r_valid) >= 2 else 0.0
        if used_pct > 0.1:
            rem_range_km = round(dist_km * (rem_pct / used_pct), 2)

    return {
        "available": True,
        "duration_s": round(dur_s, 2),
        "distance_km": round(dist_km, 4),
        "energy_wh": round(energy_wh, 4) if energy_wh is not None else None,
        "wh_per_km": wh_per_km,
        "wh_per_hr": wh_per_hr,
        "voltage_start_v": round(v_start, 3) if v_start is not None else None,
        "voltage_end_v": round(v_end, 3) if v_end is not None else None,
        "voltage_min_v": round(v_min, 3) if v_min is not None else None,
        "voltage_sag_v": v_sag,
        "mean_current_a": round(i_mean, 3) if i_mean is not None else None,
        "consumed_mah_delta": round(consumed_mah, 2) if consumed_mah is not None else None,
        "battery_remaining_pct": round(rem_pct, 1) if rem_pct is not None else None,
        "remaining_range_km": rem_range_km,
        "voltage_series": _thin_pair(t_v, v_arr) if (t_v is not None and v_arr is not None) else None,
    }


@router.get("/runs/{run_id}/maritime/endurance")
def endurance(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_endurance(db, r)


# ---------- 5. Comms Link Quality ----------

def compute_comms(db: Session, run: Run) -> dict:
    chans = _chans(db, run.id)
    drop_c = _pick_first(chans, "SYS_STATUS.drop_rate_comm")
    rssi_c = _pick_first(chans, "RADIO_STATUS.rssi", "RC_CHANNELS.rssi", "RADIO_STATUS.remrssi")
    noise_c = _pick_first(chans, "RADIO_STATUS.noise", "RADIO_STATUS.remnoise")

    if drop_c is None and rssi_c is None:
        return {"available": False, "reason": "no comms drop rate or RSSI channels in run"}

    # Optional distance & depth context
    dist_t, dist_m = None, None
    lat_c = _pick_first(chans, "GGA.lat", "RMC.lat", "GNSS.lat", "GLOBAL_POSITION_INT.lat", "sonar.lat")
    lon_c = _pick_first(chans, "GGA.lon", "RMC.lon", "GNSS.lon", "GLOBAL_POSITION_INT.lon", "sonar.lon")
    if lat_c and lon_c:
        tl, la = _fetch(run, lat_c)
        _, lo = _fetch(run, lon_c)
        la, lo = tracks._scale(la, lat_c.unit, "deg"), tracks._scale(lo, lon_c.unit, "deg")
        ok = np.isfinite(la) & np.isfinite(lo) & ~((la == 0) & (lo == 0))
        if ok.sum() >= 2:
            e, n = _enu_from_ll(la[ok], lo[ok])
            dist_t, dist_m = tl[ok], np.hypot(e, n)

    depth_c = _pick_first(chans, "cnv.depth_m", "DPT.depth_m", "DBT.depth_m", "sonar.sensor_depth_m", "VFR_HUD.alt")
    dep_t, dep_m = (_fetch(run, depth_c) if depth_c else (None, None))
    if dep_m is not None and depth_c.name == "VFR_HUD.alt":
        dep_m = np.maximum(0.0, -dep_m)

    drop_mean = drop_max = None
    drop_series = None
    if drop_c is not None:
        td, vd = _fetch(run, drop_c)
        pct = vd / 100.0 if drop_c.unit in ("c%", "") and vd.max() > 100 else vd  # MAVLink c% = 0.01%
        if drop_c.unit == "c%":
            pct = vd / 100.0
        drop_mean = round(float(pct.mean()), 3)
        drop_max = round(float(pct.max()), 3)
        drop_series = _thin_pair(td, pct)

    rssi_mean = rssi_min = None
    rssi_series = None
    if rssi_c is not None:
        tr, vr = _fetch(run, rssi_c)
        rssi_mean = round(float(vr.mean()), 2)
        rssi_min = round(float(vr.min()), 2)
        rssi_series = _thin_pair(tr, vr)

    noise_mean = None
    if noise_c is not None:
        _, vn = _fetch(run, noise_c)
        noise_mean = round(float(vn.mean()), 2)

    vs_context = []
    ref_c = drop_c or rssi_c
    t_ref, v_ref = _fetch(run, ref_c)
    if ref_c == drop_c and ref_c.unit == "c%":
        v_ref = v_ref / 100.0
    idx = np.unique(np.linspace(0, len(t_ref) - 1, min(len(t_ref), 100)).astype(int))
    d_interp = np.interp(t_ref[idx], dist_t, dist_m) if dist_t is not None else None
    z_interp = np.interp(t_ref[idx], dep_t, dep_m) if dep_t is not None else None
    for k, i in enumerate(idx):
        vs_context.append({
            "t": round(float(t_ref[i]), 2),
            "value": round(float(v_ref[i]), 3),
            "distance_m": round(float(d_interp[k]), 2) if d_interp is not None else None,
            "depth_m": round(float(z_interp[k]), 2) if z_interp is not None else None,
        })

    return {
        "available": True,
        "drop_channel": drop_c.name if drop_c else None,
        "rssi_channel": rssi_c.name if rssi_c else None,
        "mean_drop_rate_pct": drop_mean,
        "max_drop_rate_pct": drop_max,
        "mean_rssi": rssi_mean,
        "min_rssi": rssi_min,
        "mean_noise": noise_mean,
        "drop_series": drop_series,
        "rssi_series": rssi_series,
        "vs_distance_depth": vs_context,
    }


@router.get("/runs/{run_id}/maritime/comms")
def comms_quality(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_comms(db, r)


# ---------- 6. Sonar Viewer (XTF) ----------

@router.get("/runs/{run_id}/maritime/sonar")
def sonar_waterfall(run_id: uuid.UUID, max_pings: int = Query(300, ge=10, le=1000),
                    max_bins: int = Query(256, ge=16, le=1024),
                    channel: int | None = None,
                    c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    if r.format != "xtf":
        return {"available": False, "reason": "sonar waterfall requires a Triton .xtf run"}
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "sonar.xtf")
        storage.get_raw(r.object_key, path)
        wf = maritime_parsers.extract_sonar_waterfall(path, max_pings=max_pings, max_bins=max_bins, channel=channel)
    return {"available": True, **wf}


# ---------- 7. Weather Overlay ----------

def compute_weather(db: Session, run: Run) -> dict:
    chans = _chans(db, run.id)
    recorded = ((run.meta or {}).get("maritime") or {}).get("weather") or {}

    extracted: dict = {}
    wind_c = _pick_first(chans, "MWV.wind_speed_true_ms", "MWV.wind_speed_rel_ms", "N2K.wind_speed_ms",
                         "N2K.wind_speed_true_ms")
    wdir_c = _pick_first(chans, "MWV.wind_angle_true_deg", "MWV.wind_angle_rel_deg", "N2K.wind_angle_deg")
    wtemp_c = _pick_first(chans, "MTW.water_temp_c", "N2K.water_temp_c", "cnv.temperature_c", "sonar.water_temp_c")
    atemp_c = _pick_first(chans, "N2K.air_temp_c", "N2K.temp_c")
    pres_c = _pick_first(chans, "N2K.pressure_hpa")

    tw, vw = (_fetch(run, wind_c) if wind_c else (None, None))
    if vw is not None and len(vw):
        extracted["wind_speed_ms_mean"] = round(float(vw.mean()), 2)
        extracted["wind_speed_kn_mean"] = round(float(vw.mean() / 0.514444), 2)
        extracted["wind_speed_kn_max"] = round(float(vw.max() / 0.514444), 2)
    if wdir_c is not None:
        _, wd = _fetch(run, wdir_c)
        extracted["wind_dir_deg_mean"] = round(float(wd.mean()), 1)
    if wtemp_c is not None:
        _, wt = _fetch(run, wtemp_c)
        extracted["water_temp_c"] = round(float(wt.mean()), 2)
    if atemp_c is not None:
        _, at = _fetch(run, atemp_c)
        extracted["air_temp_c"] = round(float(at.mean()), 2)
    if pres_c is not None:
        _, pr = _fetch(run, pres_c)
        extracted["pressure_hpa"] = round(float(pr.mean()), 1)

    # Sea-state vs vehicle speed / roll / pitch correlation
    roll_c = _pick_first(chans, "N2K.roll_deg", "ATTITUDE.roll", "sonar.roll_deg", "vehicle_attitude.roll_deg")
    pitch_c = _pick_first(chans, "N2K.pitch_deg", "ATTITUDE.pitch", "sonar.pitch_deg", "vehicle_attitude.pitch_deg")
    spd_c = _pick_first(chans, "N2K.sog_m_s", "N2K.water_speed_m_s", "RMC.sog_kn", "VHW.water_speed_kn", "sonar.speed")

    corr: dict = {}
    if roll_c is not None:
        tr, vr = _fetch(run, roll_c)
        if roll_c.unit == "rad":
            vr = np.degrees(vr)
        corr["roll_rms_deg"] = round(float(np.sqrt(np.mean(vr ** 2))), 3)
        corr["roll_max_abs_deg"] = round(float(np.max(np.abs(vr))), 3)
        if vw is not None and len(tw) >= 5 and len(tr) >= 5:
            wi = np.interp(tr, tw, vw)
            if np.std(wi) > 1e-6 and np.std(vr) > 1e-6:
                corr["wind_vs_roll_r"] = round(float(np.corrcoef(wi, np.abs(vr))[0, 1]), 3)
    if pitch_c is not None:
        tp, vp = _fetch(run, pitch_c)
        if pitch_c.unit == "rad":
            vp = np.degrees(vp)
        corr["pitch_rms_deg"] = round(float(np.sqrt(np.mean(vp ** 2))), 3)
        if vw is not None and len(tw) >= 5 and len(tp) >= 5:
            wi = np.interp(tp, tw, vw)
            if np.std(wi) > 1e-6 and np.std(vp) > 1e-6:
                corr["wind_vs_pitch_r"] = round(float(np.corrcoef(wi, np.abs(vp))[0, 1]), 3)
    if spd_c is not None:
        ts, vs = _fetch(run, spd_c)
        sm = vs * 0.514444 if spd_c.unit == "kn" else vs
        corr["speed_mean_ms"] = round(float(sm.mean()), 3)
        if vw is not None and len(tw) >= 5 and len(ts) >= 5:
            wi = np.interp(ts, tw, vw)
            if np.std(wi) > 1e-6 and np.std(sm) > 1e-6:
                corr["wind_vs_speed_r"] = round(float(np.corrcoef(wi, sm)[0, 1]), 3)

    # Estimate Beaufort / sea state from wind if not manually recorded
    merged = {**extracted, **recorded}
    if "sea_state" not in merged and "wind_speed_kn_mean" in extracted:
        wkn = extracted["wind_speed_kn_mean"]
        # WMO Douglas / Beaufort approximation
        merged["estimated_sea_state"] = min(9, int(wkn // 6))

    return {
        "available": bool(merged or corr),
        "recorded": recorded,
        "extracted": extracted,
        "conditions": merged,
        "correlation": corr,
    }


@router.get("/runs/{run_id}/maritime/weather")
def get_weather(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_weather(db, r)


@router.post("/runs/{run_id}/maritime/weather")
def set_weather(run_id: uuid.UUID, body: WeatherIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    payload = {k: v for k, v in body.model_dump().items() if v is not None and v != ""}
    meta = dict(r.meta or {})
    maritime_meta = dict(meta.get("maritime") or {})
    maritime_meta["weather"] = payload
    meta["maritime"] = maritime_meta
    r.meta = meta
    rep = db.scalar(select(SeaTrialReport).where(SeaTrialReport.run_id == r.id))
    if rep is not None:
        rep.weather = payload
    c.audit(db, "maritime.weather.set", "run", r.id, **payload)
    db.commit()
    return compute_weather(db, r)


# ---------- 8. Planned vs Actual Mission Map Overlay ----------

def _point_to_seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def compute_planned_route(db: Session, run: Run) -> dict:
    route = ((run.meta or {}).get("maritime") or {}).get("planned_route")
    chans = _chans(db, run.id)
    lat_c = _pick_first(chans, "GGA.lat", "RMC.lat", "GNS.lat", "GNSS.lat", "GLOBAL_POSITION_INT.lat",
                        "vehicle_gps_position.lat", "sonar.lat")
    lon_c = _pick_first(chans, "GGA.lon", "RMC.lon", "GNS.lon", "GNSS.lon", "GLOBAL_POSITION_INT.lon",
                        "vehicle_gps_position.lon", "sonar.lon")
    actual_pts: list[list[float]] = []
    la = lo = None
    if lat_c and lon_c:
        _, la_r = _fetch(run, lat_c)
        _, lo_r = _fetch(run, lon_c)
        la_r, lo_r = tracks._scale(la_r, lat_c.unit, "deg"), tracks._scale(lo_r, lon_c.unit, "deg")
        ok = (np.isfinite(la_r) & np.isfinite(lo_r) & ~((la_r == 0) & (lo_r == 0))
              & (np.abs(la_r) <= 90) & (np.abs(lo_r) <= 180))
        if ok.any():
            la, lo = la_r[ok], lo_r[ok]
            idx = np.unique(np.linspace(0, len(la) - 1, min(len(la), 300)).astype(int))
            actual_pts = [[round(float(la[i]), 7), round(float(lo[i]), 7)] for i in idx]

    if not route:
        return {"available": False, "route": None, "actual_track": actual_pts, "xte": None}

    wps = np.asarray(route["waypoints"], dtype=np.float64)
    la0, lo0 = float(wps[0, 0]), float(wps[0, 1])
    we, wn = _enu_from_ll(wps[:, 0], wps[:, 1], la0, lo0)
    planned_dist = float(np.sum(np.hypot(np.diff(we), np.diff(wn))))

    xte_summary = None
    if la is not None and len(la):
        ae, an = _enu_from_ll(la, lo, la0, lo0)
        actual_dist = float(np.sum(np.hypot(np.diff(ae), np.diff(an)))) if len(ae) > 1 else 0.0
        dists = np.array([
            min(_point_to_seg_dist(float(px), float(py), float(we[k]), float(wn[k]), float(we[k + 1]), float(wn[k + 1]))
                for k in range(len(we) - 1))
            for px, py in zip(ae, an, strict=False)
        ])
        xte_summary = {
            "mean_xte_m": round(float(dists.mean()), 3),
            "rms_xte_m": round(float(np.sqrt(np.mean(dists ** 2))), 3),
            "max_xte_m": round(float(dists.max()), 3),
            "planned_distance_m": round(planned_dist, 2),
            "actual_distance_m": round(actual_dist, 2),
            "series": np.round(dists[:: max(1, len(dists) // 200)], 3).tolist(),
        }

    return {
        "available": True,
        "route": route,
        "actual_track": actual_pts,
        "xte": xte_summary,
    }


@router.get("/runs/{run_id}/maritime/planned-route")
def get_planned_route(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")
    return compute_planned_route(db, r)


@router.post("/runs/{run_id}/maritime/planned-route")
def set_planned_route(run_id: uuid.UUID, body: PlannedRouteIn, c: Ctx = Depends(ctx),
                      db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    for pt in body.waypoints:
        if len(pt) != 2 or not (-90 <= pt[0] <= 90) or not (-180 <= pt[1] <= 180):
            raise HTTPException(422, "each waypoint must be [lat, lon] in valid WGS84 range")
    meta = dict(r.meta or {})
    maritime_meta = dict(meta.get("maritime") or {})
    maritime_meta["planned_route"] = {"name": body.name, "waypoints": body.waypoints}
    meta["maritime"] = maritime_meta
    r.meta = meta
    c.audit(db, "maritime.route.set", "run", r.id, name=body.name, waypoints=len(body.waypoints))
    db.commit()
    return compute_planned_route(db, r)


# ---------- 9. Sea Trial Auto-Validation & Certification Reports ----------

def _report_out(db: Session, rep: SeaTrialReport, run: Run) -> dict:
    cert_email = None
    if rep.certified_by:
        u = db.get(User, rep.certified_by)
        cert_email = u.email if u else None
    asset = db.get(Asset, rep.vessel_asset_id) if rep.vessel_asset_id else None
    return {
        "id": rep.id,
        "run_id": rep.run_id,
        "run_name": run.name,
        "sha256": run.sha256,
        "vessel_asset_id": rep.vessel_asset_id,
        "vessel_name": asset.name if asset else None,
        "verdict": rep.verdict,
        "metrics": rep.metrics,
        "weather": rep.weather,
        "certified_by": cert_email,
        "certified_at": rep.certified_at,
        "created_at": rep.created_at,
    }


@router.post("/runs/{run_id}/sea-trial/validate")
def validate_sea_trial(run_id: uuid.UUID, body: ValidateIn | None = None,
                       c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")

    cfg = body or ValidateIn()
    nav = compute_nav_drift(db, r)
    dives = compute_dives(db, r)
    acoustic = compute_acoustic(db, r)
    endur = compute_endurance(db, r)
    comms = compute_comms(db, r)
    weather = compute_weather(db, r)
    route = compute_planned_route(db, r)

    checks = list(db.scalars(select(CheckResult).where(CheckResult.run_id == r.id)))
    checks_total = sum(1 for ck in checks if ck.passed is not None)
    checks_failed = sum(1 for ck in checks if ck.passed is False)

    prof = db.scalar(select(VesselProfile).where(VesselProfile.asset_id == r.asset_id)) if r.asset_id else None
    open_crit_faults = 0
    if r.asset_id:
        open_crit_faults = sum(
            1 for lg in db.scalars(select(VesselLog).where(VesselLog.asset_id == r.asset_id,
                                                           VesselLog.kind == "fault",
                                                           VesselLog.resolved_at.is_(None)))
            if lg.severity in ("high", "critical")
        )

    reasons: list[str] = []
    verdict = "pass"
    if checks_failed > 0:
        verdict = "fail"
        reasons.append(f"{checks_failed} of {checks_total} range limit check(s) failed")
    if prof and prof.max_depth_m is not None and dives.get("available"):
        if dives["max_depth_m"] > prof.max_depth_m:
            verdict = "fail"
            reasons.append(f"max depth {dives['max_depth_m']:.2f} m exceeds hull rating {prof.max_depth_m:.1f} m")
    if cfg.max_nav_drift_m and nav.get("available") and nav["max_drift_m"] > cfg.max_nav_drift_m:
        if verdict == "pass":
            verdict = "conditional"
        reasons.append(f"nav drift {nav['max_drift_m']:.2f} m > limit {cfg.max_nav_drift_m:.1f} m")
    if comms.get("available") and comms.get("max_drop_rate_pct") is not None:
        if comms["max_drop_rate_pct"] > cfg.max_comms_drop_pct:
            if verdict == "pass":
                verdict = "conditional"
            reasons.append(f"comms drop {comms['max_drop_rate_pct']:.1f}% > {cfg.max_comms_drop_pct:.1f}%")
    if open_crit_faults > 0:
        if verdict == "pass":
            verdict = "conditional"
        reasons.append(f"{open_crit_faults} open high/critical vessel fault(s)")

    metrics = {
        "duration_s": round((r.t_end_ns - r.t_start_ns) / 1e9, 2) if r.t_start_ns is not None else None,
        "checks_total": checks_total,
        "checks_failed": checks_failed,
        "nav_drift": {k: nav.get(k) for k in ("available", "cep50_m", "cep95_m", "max_drift_m",
                                              "drift_pct", "track_distance_m")},
        "dives": {k: dives.get(k) for k in ("available", "max_depth_m", "dive_count", "mean_depth_m")},
        "acoustic": {k: acoustic.get(k) for k in ("available", "primary_channel", "broadband_rms",
                                                  "dominant_hz", "peaks_hz")},
        "endurance": {k: endur.get(k) for k in ("available", "energy_wh", "wh_per_km", "wh_per_hr",
                                                "voltage_sag_v", "battery_remaining_pct")},
        "comms": {k: comms.get(k) for k in ("available", "mean_drop_rate_pct", "max_drop_rate_pct", "mean_rssi")},
        "planned_xte": route.get("xte"),
        "reasons": reasons,
        "notes": cfg.notes,
    }

    rep = db.scalar(select(SeaTrialReport).where(SeaTrialReport.run_id == r.id))
    now_dt = datetime.now(UTC)
    if rep is None:
        rep = SeaTrialReport(org_id=c.org.id, run_id=r.id, vessel_asset_id=r.asset_id, verdict=verdict,
                             metrics=metrics, weather=weather.get("conditions", {}),
                             certified_by=c.user.id, certified_at=now_dt)
        db.add(rep)
    else:
        rep.vessel_asset_id = r.asset_id
        rep.verdict = verdict
        rep.metrics = metrics
        rep.weather = weather.get("conditions", {})
        rep.certified_by = c.user.id
        rep.certified_at = now_dt
    db.flush()

    if r.asset_id:
        db.add(VesselLog(
            org_id=c.org.id, asset_id=r.asset_id, kind="sea_trial",
            severity="low" if verdict == "pass" else "medium" if verdict == "conditional" else "high",
            title=f"Sea trial validated: {verdict.upper()} ({r.name})",
            detail="; ".join(reasons) if reasons else "All sea-trial checks within limits",
            run_id=r.id, created_by=c.user.id,
        ))
    c.audit(db, "maritime.seatrial.validate", "sea_trial_report", rep.id, run_id=str(r.id), verdict=verdict)
    db.commit()
    return _report_out(db, rep, r)


@router.get("/runs/{run_id}/sea-trial")
def get_sea_trial(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    rep = db.scalar(select(SeaTrialReport).where(SeaTrialReport.run_id == r.id))
    if rep is None:
        raise HTTPException(404, "sea trial report not generated yet — POST /runs/{id}/sea-trial/validate")
    return _report_out(db, rep, r)


@router.get("/runs/{run_id}/certification.html", response_class=HTMLResponse)
def certification_html(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Light-mode printable Sea Trial Compliance Certificate linked to immutable raw SHA-256."""
    r, _ = _run(db, c, run_id)
    if r.status != "ready":
        raise HTTPException(409, f"run is {r.status}")

    rep = db.scalar(select(SeaTrialReport).where(SeaTrialReport.run_id == r.id))
    if rep is None:
        # Compute live preview without mutating DB so GET remains safe/idempotent
        nav = compute_nav_drift(db, r)
        dives = compute_dives(db, r)
        acoustic = compute_acoustic(db, r)
        endur = compute_endurance(db, r)
        comms = compute_comms(db, r)
        weather = compute_weather(db, r).get("conditions", {})
        checks_rows = db.execute(select(CheckResult, Limit, TestPoint)
                                 .join(Limit, Limit.id == CheckResult.limit_id)
                                 .join(TestPoint, TestPoint.id == CheckResult.test_point_id)
                                 .where(CheckResult.run_id == r.id)).all()
        failed_n = sum(1 for cr, _, _ in checks_rows if cr.passed is False)
        verdict = "fail" if failed_n else "pass"
        cert_by = c.user.email
        cert_at = datetime.now(UTC).isoformat()
    else:
        m = rep.metrics
        nav = m.get("nav_drift", {})
        dives = m.get("dives", {})
        acoustic = m.get("acoustic", {})
        endur = m.get("endurance", {})
        comms = m.get("comms", {})
        weather = rep.weather or {}
        verdict = rep.verdict
        u = db.get(User, rep.certified_by) if rep.certified_by else None
        cert_by = u.email if u else c.user.email
        cert_at = rep.certified_at.isoformat() if rep.certified_at else ""
        checks_rows = db.execute(select(CheckResult, Limit, TestPoint)
                                 .join(Limit, Limit.id == CheckResult.limit_id)
                                 .join(TestPoint, TestPoint.id == CheckResult.test_point_id)
                                 .where(CheckResult.run_id == r.id)).all()

    asset = db.get(Asset, r.asset_id) if r.asset_id else None
    prof = db.scalar(select(VesselProfile).where(VesselProfile.asset_id == asset.id)) if asset else None
    e = html.escape

    def kv_rows(pairs: list[tuple[str, str]]) -> str:
        return "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in pairs)

    kind_lbl = f"{prof.hull_class} ({asset.kind})" if (prof and prof.hull_class) else (asset.kind if asset else "—")
    vessel_rows = [
        ("Vessel / Asset", asset.name if asset else "Unassigned"),
        ("Class / Kind", kind_lbl),
        ("Serial / IMO / MMSI", " / ".join(x for x in [asset.serial if asset else "", prof.imo if prof else "",
                                                      prof.mmsi if prof else ""] if x) or "—"),
        ("Callsign", prof.callsign if (prof and prof.callsign) else "—"),
        ("Max Rated Depth", f"{prof.max_depth_m} m" if (prof and prof.max_depth_m is not None) else "—"),
    ]
    comms_str = (
        f"Drop {comms.get('mean_drop_rate_pct')}% (max {comms.get('max_drop_rate_pct')}%) "
        f"· RSSI {comms.get('mean_rssi')}"
    )
    metric_rows = [
        ("Nav Drift (CEP50 / CEP95 / Max)",
         f"{nav.get('cep50_m')} m / {nav.get('cep95_m')} m / {nav.get('max_drift_m')} m ({nav.get('drift_pct')}%)"
         if nav.get("available") else "N/A"),
        ("Dive / Cast Profile",
         f"Max depth {dives.get('max_depth_m')} m · {dives.get('dive_count')} segment(s)"
         if dives.get("available") else "N/A"),
        ("Acoustic Signature",
         f"Dominant {acoustic.get('dominant_hz')} Hz · RMS {acoustic.get('broadband_rms')}"
         if acoustic.get("available") else "N/A"),
        ("Endurance & Battery",
         f"{endur.get('energy_wh')} Wh · {endur.get('wh_per_km')} Wh/km · sag {endur.get('voltage_sag_v')} V"
         if endur.get("available") else "N/A"),
        ("Comms Link Quality", comms_str if comms.get("available") else "N/A"),
    ]
    weather_rows = ([(k.replace("_", " ").title(), str(v)) for k, v in weather.items()]
                    or [("Conditions", "Not recorded")])
    check_html = "".join(
        f"<tr><td>{'PASS' if cr.passed else 'FAIL' if cr.passed is False else 'N/A'}</td>"
        f"<td>{e(tp.code)} · {e(tp.title)}</td><td class='mono'>{e(lim.channel)}</td><td>{e(cr.detail)}</td></tr>"
        for cr, lim, tp in checks_rows
    ) or "<tr><td colspan=4>No test-plan limit checks attached to this program.</td></tr>"

    badge_cls = "pass" if verdict == "pass" else "fail" if verdict == "fail" else "cond"
    c.audit(db, "maritime.certification.export", "run", r.id, verdict=verdict)
    db.commit()

    return f"""<!doctype html><meta charset=utf-8>
<title>Sea Trial Compliance Certificate · {e(r.name)}</title>
<style>
  body {{ font: 12px/1.5 system-ui, -apple-system, sans-serif; margin: 28px; color: #111; background: #fff; }}
  h1 {{ margin: 0 0 4px; font-size: 20px; }}
  h2 {{ margin: 20px 0 8px; font-size: 13px; text-transform: uppercase; letter-spacing: 0.06em; color: #444; }}
  table {{ border-collapse: collapse; width: 100%; margin: 6px 0 14px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 6px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #f8fafc; width: 240px; font-weight: 600; }}
  .mono {{ font: 11px ui-monospace, Menlo, monospace; word-break: break-all; }}
  .head {{ display: flex; justify-content: space-between; align-items: center;
    border-bottom: 2px solid #111; padding-bottom: 12px; margin-bottom: 16px; }}
  .verdict {{ font: 700 13px ui-monospace, monospace; padding: 5px 12px;
    border-radius: 4px; text-transform: uppercase; }}
  .verdict.pass {{ background: #e3f4e6; color: #08801a; border: 1px solid #08801a; }}
  .verdict.fail {{ background: #fdecec; color: #c62828; border: 1px solid #c62828; }}
  .verdict.cond {{ background: #fdf3dc; color: #a15c00; border: 1px solid #a15c00; }}
  .signoff {{ margin-top: 24px; border: 1px solid #94a3b8; padding: 12px 16px; background: #f8fafc; }}
</style>
<div class=head>
  <div><h1>REDline Sea Trial Compliance Certificate</h1>
  <div>Run <b>{e(r.name)}</b> · Format <span class=mono>{e(r.format)}</span> · Size {r.size_bytes:,} bytes</div></div>
  <div class="verdict {badge_cls}">VERDICT: {e(verdict.upper())}</div>
</div>
<h2>1. Raw Telemetry Provenance</h2>
<table>
  <tr><th>Source Filename</th><td class=mono>{e(r.filename)}</td></tr>
  <tr><th>Immutable SHA-256</th><td class=mono>{e(r.sha256)}</td></tr>
  <tr><th>Samples</th><td>{r.sample_count:,}</td></tr>
</table>
<h2>2. Vessel Identity</h2>
<table>{kv_rows(vessel_rows)}</table>
<h2>3. Sea Trial Performance Summary</h2>
<table>{kv_rows(metric_rows)}</table>
<h2>4. Weather &amp; Metocean Conditions</h2>
<table>{kv_rows(weather_rows)}</table>
<h2>5. Test-Point Verification Checks</h2>
<table><tr><th>Result</th><th>Test Point</th><th>Channel</th><th>Detail</th></tr>{check_html}</table>
<div class=signoff>
  <b>Certification Sign-Off:</b> Certified by <span class=mono>{e(cert_by)}</span>
  at <span class=mono>{e(cert_at)}</span>.<br>
  <span class=mono>Re-hash raw object in immutable storage to verify SHA-256 {e(r.sha256[:16])}…</span>
</div>"""
