"""P10 Autonomy Data: label schemas, time-series segment annotation + auto-proposal, dataset curation + export.

Every curated dataset locks approved DataSegments and records an immutable manifest mapping every segment to its
source Run's raw file SHA-256. Dataset exports slice real ClickHouse samples to [t0_s, t1_s] with full provenance.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import staticfire, storage
from .access import _can_write, _deny_external, _program, _readable_programs, _run
from .auth import Ctx, ctx
from .db import get_db
from .models import AutonomyDataset, Channel, DataSegment, LabelSchema, Program, Run, User

router = APIRouter()

NAV_STATE_NAMES = {
    0: "manual",
    1: "altitude",
    2: "position",
    3: "mission",
    4: "hold",
    5: "return",
    6: "rc_recovery",
    10: "acro",
    12: "descend",
    14: "offboard",
    15: "stabilized",
    17: "takeoff",
    18: "land",
    21: "orbit",
}


def _member(db: Session, c: Ctx, program_id: uuid.UUID):
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    return p, role


# =====================================================================
# 1. Label Schemas
# =====================================================================


class LabelDefIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    color: str = Field("#338ced", max_length=32)
    description: str = Field("", max_length=500)


class SchemaIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    labels: list[LabelDefIn] = Field(min_length=1, max_length=100)


def _schema_out(s: LabelSchema) -> dict:
    return {
        "id": s.id,
        "program_id": s.program_id,
        "name": s.name,
        "labels": s.labels or [],
        "created_at": s.created_at,
    }


@router.get("/programs/{program_id}/label-schemas")
def list_label_schemas(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    rows = db.scalars(select(LabelSchema).where(LabelSchema.program_id == p.id).order_by(LabelSchema.name))
    return [_schema_out(x) for x in rows]


@router.post("/programs/{program_id}/label-schemas", status_code=201)
def create_label_schema(program_id: uuid.UUID, body: SchemaIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    s = LabelSchema(
        org_id=c.org.id,
        program_id=p.id,
        name=body.name,
        labels=[x.model_dump() for x in body.labels],
        created_by=c.user.id,
    )
    db.add(s)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"label schema {body.name} already exists") from None
    c.audit(db, "autonomy.schema.create", "label_schema", s.id, name=s.name, count=len(body.labels))
    db.commit()
    return _schema_out(s)


@router.delete("/label-schemas/{schema_id}", status_code=204)
def delete_label_schema(schema_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    s = db.scalar(select(LabelSchema).where(LabelSchema.id == schema_id, LabelSchema.org_id == c.org.id))
    if s is None:
        raise HTTPException(404, "label schema not found")
    _, role = _member(db, c, s.program_id)
    _can_write(c, role)
    db.delete(s)
    c.audit(db, "autonomy.schema.delete", "label_schema", s.id, name=s.name)
    db.commit()


# =====================================================================
# 2. Data Segments + Auto-Propose from Real Telemetry
# =====================================================================


class SegmentIn(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    split: Literal["train", "val", "test"] = "train"
    t0_s: float = Field(ge=0)
    t1_s: float = Field(gt=0)
    source: Literal["human", "auto_rule", "ai_watch"] = "human"
    notes: str = Field("", max_length=5000)
    channels: list[str] = Field(default_factory=list, max_length=100)


class SegmentReviewIn(BaseModel):
    review_status: Literal["draft", "approved", "rejected"]
    split: Literal["train", "val", "test"] | None = None
    label: str | None = Field(None, min_length=1, max_length=100)
    notes: str | None = Field(None, max_length=5000)


def _segment_out(
    seg: DataSegment,
    runs: dict[uuid.UUID, Run] | None = None,
    users: dict[uuid.UUID, str] | None = None,
) -> dict:
    r = runs.get(seg.run_id) if runs else None
    return {
        "id": seg.id,
        "program_id": seg.program_id,
        "run_id": seg.run_id,
        "run_name": r.name if r else None,
        "raw_sha256": r.sha256 if r else None,
        "label": seg.label,
        "split": seg.split,
        "t0_s": seg.t0_s,
        "t1_s": seg.t1_s,
        "source": seg.source,
        "review_status": seg.review_status,
        "notes": seg.notes,
        "channels": seg.channels or [],
        "created_by": users.get(seg.created_by) if users else seg.created_by,
        "reviewed_by": users.get(seg.reviewed_by) if users and seg.reviewed_by else seg.reviewed_by,
        "created_at": seg.created_at,
    }


def _hydrate_segments(db: Session, org_id: uuid.UUID, segs: list[DataSegment]) -> list[dict]:
    if not segs:
        return []
    rids = {s.run_id for s in segs}
    runs = {r.id: r for r in db.scalars(select(Run).where(Run.id.in_(rids)))}
    users = dict(db.execute(select(User.id, User.email).where(User.org_id == org_id)).all())
    return [_segment_out(s, runs, users) for s in segs]


@router.get("/autonomy/segments")
def list_all_segments(
    program_id: uuid.UUID | None = None,
    review_status: str | None = None,
    label: str | None = None,
    split: str | None = None,
    run_id: uuid.UUID | None = None,
    c: Ctx = Depends(ctx),
    db: Session = Depends(get_db),
):
    pids = _readable_programs(db, c)
    if program_id is not None:
        _member(db, c, program_id)
        pids = [program_id]
    if not pids:
        return []
    q = select(DataSegment).where(DataSegment.org_id == c.org.id, DataSegment.program_id.in_(pids))
    if review_status:
        q = q.where(DataSegment.review_status == review_status)
    if label:
        q = q.where(DataSegment.label == label)
    if split:
        q = q.where(DataSegment.split == split)
    if run_id:
        q = q.where(DataSegment.run_id == run_id)
    segs = list(db.scalars(q.order_by(DataSegment.created_at.desc()).limit(500)))
    return _hydrate_segments(db, c.org.id, segs)


@router.get("/programs/{program_id}/segments")
def list_program_segments(
    program_id: uuid.UUID,
    review_status: str | None = None,
    run_id: uuid.UUID | None = None,
    c: Ctx = Depends(ctx),
    db: Session = Depends(get_db),
):
    p, _ = _member(db, c, program_id)
    q = select(DataSegment).where(DataSegment.program_id == p.id)
    if review_status:
        q = q.where(DataSegment.review_status == review_status)
    if run_id:
        q = q.where(DataSegment.run_id == run_id)
    segs = list(db.scalars(q.order_by(DataSegment.created_at.desc())))
    return _hydrate_segments(db, c.org.id, segs)


@router.get("/runs/{run_id}/segments")
def list_run_segments(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    segs = list(db.scalars(select(DataSegment).where(DataSegment.run_id == r.id).order_by(DataSegment.t0_s)))
    return _hydrate_segments(db, c.org.id, segs)


@router.post("/runs/{run_id}/segments", status_code=201)
def create_segment(run_id: uuid.UUID, body: SegmentIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    if body.t1_s <= body.t0_s:
        raise HTTPException(422, "t1_s must be greater than t0_s")
    if r.t_start_ns is not None and r.t_end_ns is not None:
        dur = (r.t_end_ns - r.t_start_ns) / 1e9
        if body.t0_s > dur + 0.01:
            raise HTTPException(422, f"t0_s ({body.t0_s:.2f}s) exceeds run duration ({dur:.2f}s)")
    seg = DataSegment(
        org_id=c.org.id,
        program_id=r.program_id,
        run_id=r.id,
        label=body.label.strip(),
        split=body.split,
        t0_s=float(body.t0_s),
        t1_s=float(body.t1_s),
        source=body.source,
        notes=body.notes,
        channels=body.channels,
        created_by=c.user.id,
    )
    db.add(seg)
    db.flush()
    c.audit(db, "autonomy.segment.create", "data_segment", seg.id, run=str(r.id), label=seg.label)
    db.commit()
    return _hydrate_segments(db, c.org.id, [seg])[0]


@router.post("/segments/{segment_id}/review")
def review_segment(segment_id: uuid.UUID, body: SegmentReviewIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    seg = db.scalar(select(DataSegment).where(DataSegment.id == segment_id, DataSegment.org_id == c.org.id))
    if seg is None:
        raise HTTPException(404, "segment not found")
    _, role = _member(db, c, seg.program_id)
    _can_write(c, role)
    seg.review_status = body.review_status
    if body.split is not None:
        seg.split = body.split
    if body.label is not None:
        seg.label = body.label.strip()
    if body.notes is not None:
        seg.notes = body.notes
    seg.reviewed_by = c.user.id
    c.audit(db, "autonomy.segment.review", "data_segment", seg.id, review_status=seg.review_status)
    db.commit()
    return _hydrate_segments(db, c.org.id, [seg])[0]


@router.delete("/segments/{segment_id}", status_code=204)
def delete_segment(segment_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    seg = db.scalar(select(DataSegment).where(DataSegment.id == segment_id, DataSegment.org_id == c.org.id))
    if seg is None:
        raise HTTPException(404, "segment not found")
    _, role = _member(db, c, seg.program_id)
    _can_write(c, role)
    sid_str = str(seg.id)
    for ds in db.scalars(select(AutonomyDataset).where(AutonomyDataset.program_id == seg.program_id)):
        if sid_str in [str(x) for x in (ds.segment_ids or [])]:
            raise HTTPException(409, f"segment is locked in dataset {ds.name} ({ds.version})")
    db.delete(seg)
    c.audit(db, "autonomy.segment.delete", "data_segment", seg.id)
    db.commit()


def _merge_spans(
    t: np.ndarray,
    mask: np.ndarray,
    min_dur_s: float = 0.5,
    gap_s: float = 0.8,
    pad_s: float = 0.0,
) -> list[tuple[float, float]]:
    """Group true samples in `mask` into contiguous [t0, t1] spans, bridging gaps <= gap_s."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return []
    spans: list[tuple[float, float]] = []
    a = b = float(t[idx[0]])
    for i in idx[1:]:
        ti = float(t[i])
        if ti - b <= gap_s:
            b = ti
        else:
            if b - a + 2 * pad_s >= min_dur_s:
                spans.append((max(0.0, a - pad_s), b + pad_s))
            a = b = ti
    if b - a + 2 * pad_s >= min_dur_s:
        spans.append((max(0.0, a - pad_s), b + pad_s))
    return spans


@router.post("/runs/{run_id}/segments/auto-propose")
def auto_propose_segments(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Detect real telemetry phases and events (PX4 nav_state/climb/descent, J1939 braking/overspeed,
    STANAG 4609 target lock, static-fire burn) and propose draft DataSegments."""
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    if r.status != "ready" or r.t_start_ns is None:
        raise HTTPException(409, "run must be ready to auto-propose segments")

    chans = {ch.name: ch for ch in db.scalars(select(Channel).where(Channel.run_id == r.id))}
    proposals: list[dict] = []

    def rel_t(t_ns: np.ndarray) -> np.ndarray:
        return (t_ns - r.t_start_ns) / 1e9

    # 1. PX4 flight modes (vehicle_status.nav_state)
    if "vehicle_status.nav_state" in chans:
        t_ns, v = storage.fetch_channel(r.id, chans["vehicle_status.nav_state"].id)
        if len(t_ns) >= 2:
            t = rel_t(t_ns)
            modes = np.round(v).astype(int)
            changes = np.flatnonzero(np.diff(modes) != 0)
            prev = 0
            for idx in [*changes, len(modes) - 1]:
                t0, t1 = float(t[prev]), float(t[idx])
                if t1 > t0 + 0.1:
                    m = int(modes[prev])
                    lbl = f"mode:{NAV_STATE_NAMES.get(m, str(m))}"
                    proposals.append(
                        {
                            "label": lbl,
                            "t0_s": round(t0, 3),
                            "t1_s": round(t1, 3),
                            "source": "auto_rule",
                            "notes": f"PX4 nav_state={m}",
                            "channels": [
                                ch
                                for ch in (
                                    "vehicle_status.nav_state",
                                    "vehicle_local_position.z",
                                    "vehicle_local_position.vz",
                                )
                                if ch in chans
                            ],
                        }
                    )
                prev = idx + 1 if idx + 1 < len(modes) else idx

    # 2. PX4 climb / descent (vehicle_local_position.vz, NED: negative vz is climb)
    if "vehicle_local_position.vz" in chans:
        t_ns, vz = storage.fetch_channel(r.id, chans["vehicle_local_position.vz"].id)
        if len(t_ns) >= 5:
            t = rel_t(t_ns)
            rel_ch = [ch for ch in ("vehicle_local_position.vz", "vehicle_local_position.z") if ch in chans]
            for a, b in _merge_spans(t, vz < -0.5, min_dur_s=0.8, gap_s=0.8):
                proposals.append(
                    {"label": "climb", "t0_s": round(a, 3), "t1_s": round(b, 3), "source": "auto_rule",
                     "notes": "PX4 vz < -0.5 m/s", "channels": rel_ch}
                )
            for a, b in _merge_spans(t, vz > 0.5, min_dur_s=0.8, gap_s=0.8):
                proposals.append(
                    {"label": "descent", "t0_s": round(a, 3), "t1_s": round(b, 3), "source": "auto_rule",
                     "notes": "PX4 vz > 0.5 m/s", "channels": rel_ch}
                )

    # 3. Heavy-vehicle J1939 CAN: overspeed & hard braking (ABS stop)
    if "CCVS1.WheelBasedVehicleSpeed" in chans:
        t_ns, spd = storage.fetch_channel(r.id, chans["CCVS1.WheelBasedVehicleSpeed"].id)
        if len(t_ns) >= 5:
            t = rel_t(t_ns)
            rel_ch = [ch for ch in ("CCVS1.WheelBasedVehicleSpeed", "EEC1.EngineSpeed") if ch in chans]
            for a, b in _merge_spans(t, spd > 50.0, min_dur_s=0.5, gap_s=1.0):
                proposals.append(
                    {"label": "overspeed", "t0_s": round(a, 3), "t1_s": round(b, 3), "source": "auto_rule",
                     "notes": "Wheel speed > 50 km/h", "channels": rel_ch}
                )
            dt = np.maximum(np.diff(t), 1e-3)
            dv = np.diff(spd) / dt
            for a, b in _merge_spans(t[1:], dv < -6.0, min_dur_s=0.3, gap_s=1.0, pad_s=0.2):
                proposals.append(
                    {"label": "hard_braking", "t0_s": round(a, 3), "t1_s": round(b, 3), "source": "auto_rule",
                     "notes": "Deceleration dv/dt < -6 km/h/s", "channels": rel_ch}
                )

    # 4. STANAG 4609 KLV target lock
    if "target.lat" in chans:
        t_ns, lat = storage.fetch_channel(r.id, chans["target.lat"].id)
        if len(t_ns):
            t = rel_t(t_ns)
            rel_ch = [
                ch
                for ch in ("target.lat", "target.lon", "sensor.slant_range", "platform.ground_speed")
                if ch in chans
            ]
            for a, b in _merge_spans(t, np.isfinite(lat), min_dur_s=0.5, gap_s=2.0, pad_s=0.5):
                proposals.append(
                    {"label": "target_lock", "t0_s": round(a, 3), "t1_s": round(b, 3), "source": "auto_rule",
                     "notes": "MISB ST 0601 target track active", "channels": rel_ch}
                )

    # 5. Static fire burn window
    thrust_ch = staticfire.pick(list(chans.values()), staticfire.THRUST_HINT, staticfire.THRUST_UNITS)
    if thrust_ch is not None:
        t_ns, f = storage.fetch_channel(r.id, thrust_ch.id)
        if len(t_ns) >= 10:
            try:
                b = staticfire.burn(rel_t(t_ns), f)
                if b["t_burnout_s"] > b["t_ignition_s"]:
                    proposals.append(
                        {
                            "label": "motor_burn",
                            "t0_s": round(b["t_ignition_s"], 3),
                            "t1_s": round(b["t_burnout_s"], 3),
                            "source": "auto_rule",
                            "notes": f"Peak {b['peak_thrust_n']:.1f} N · Impulse {b['total_impulse_ns']:.1f} N·s",
                            "channels": [thrust_ch.name],
                        }
                    )
            except ValueError:
                pass

    existing = {
        (s.label, round(s.t0_s, 2), round(s.t1_s, 2))
        for s in db.scalars(select(DataSegment).where(DataSegment.run_id == r.id))
    }
    created: list[DataSegment] = []
    for p in proposals:
        if p["t1_s"] <= p["t0_s"]:
            continue
        key = (p["label"], round(p["t0_s"], 2), round(p["t1_s"], 2))
        if key in existing:
            continue
        existing.add(key)
        seg = DataSegment(
            org_id=c.org.id,
            program_id=r.program_id,
            run_id=r.id,
            label=p["label"],
            split="train",
            t0_s=p["t0_s"],
            t1_s=p["t1_s"],
            source=p["source"],
            review_status="draft",
            notes=p["notes"],
            channels=p["channels"],
            created_by=c.user.id,
        )
        db.add(seg)
        created.append(seg)
    db.flush()
    c.audit(db, "autonomy.segment.auto_propose", "run", r.id, proposed=len(created))
    db.commit()
    return _hydrate_segments(db, c.org.id, created)


# =====================================================================
# 3. Curated Datasets & Real Sample Export with SHA-256 Lineage
# =====================================================================


class DatasetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)
    version: str = Field("v1", min_length=1, max_length=40)
    segment_ids: list[uuid.UUID] = Field(min_length=1, max_length=2000)
    channels: list[str] = Field(default_factory=list, max_length=200)
    sample_rate_hz: float | None = Field(None, gt=0, le=10_000)


def _dataset_out(ds: AutonomyDataset, program_name: str = "") -> dict:
    return {
        "id": ds.id,
        "program_id": ds.program_id,
        "program_name": program_name,
        "name": ds.name,
        "description": ds.description,
        "version": ds.version,
        "segment_ids": ds.segment_ids or [],
        "channels": ds.channels or [],
        "sample_rate_hz": ds.sample_rate_hz,
        "manifest": ds.manifest or {},
        "created_at": ds.created_at,
    }


@router.get("/autonomy/datasets")
def list_all_datasets(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    pids = _readable_programs(db, c)
    if not pids:
        return []
    names = dict(db.execute(select(Program.id, Program.name).where(Program.id.in_(pids))).all())
    rows = db.scalars(
        select(AutonomyDataset)
        .where(AutonomyDataset.org_id == c.org.id, AutonomyDataset.program_id.in_(pids))
        .order_by(AutonomyDataset.created_at.desc())
    )
    return [_dataset_out(d, names.get(d.program_id, "")) for d in rows]


@router.get("/programs/{program_id}/datasets")
def list_program_datasets(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    rows = db.scalars(
        select(AutonomyDataset).where(AutonomyDataset.program_id == p.id).order_by(AutonomyDataset.created_at.desc())
    )
    return [_dataset_out(d, p.name) for d in rows]


@router.post("/programs/{program_id}/datasets", status_code=201)
def create_dataset(program_id: uuid.UUID, body: DatasetIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    segs = list(
        db.scalars(
            select(DataSegment).where(
                DataSegment.id.in_(body.segment_ids),
                DataSegment.program_id == p.id,
                DataSegment.org_id == c.org.id,
            )
        )
    )
    if len(segs) != len(set(body.segment_ids)):
        raise HTTPException(404, "one or more segments not found in this program")
    unapproved = [str(s.id) for s in segs if s.review_status != "approved"]
    if unapproved:
        raise HTTPException(409, f"all dataset segments must be approved before locking ({len(unapproved)} unapproved)")

    runs = {r.id: r for r in db.scalars(select(Run).where(Run.id.in_({s.run_id for s in segs})))}
    splits: dict[str, int] = {}
    labels: dict[str, int] = {}
    inferred_channels: list[str] = []
    seen_ch: set[str] = set()
    for s in segs:
        splits[s.split] = splits.get(s.split, 0) + 1
        labels[s.label] = labels.get(s.label, 0) + 1
        for ch in s.channels or []:
            if ch not in seen_ch:
                seen_ch.add(ch)
                inferred_channels.append(ch)
    ch_list = body.channels or inferred_channels

    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "program_id": str(p.id),
        "dataset_name": body.name,
        "version": body.version,
        "segment_count": len(segs),
        "splits": splits,
        "labels": labels,
        "channels": ch_list,
        "sample_rate_hz": body.sample_rate_hz,
        "sources": {
            str(r.id): {
                "name": r.name,
                "filename": r.filename,
                "format": r.format,
                "sha256": r.sha256,
                "size_bytes": r.size_bytes,
            }
            for r in runs.values()
        },
        "segments": [
            {
                "segment_id": str(s.id),
                "run_id": str(s.run_id),
                "raw_sha256": runs[s.run_id].sha256,
                "label": s.label,
                "split": s.split,
                "t0_s": s.t0_s,
                "t1_s": s.t1_s,
                "source": s.source,
                "channels": s.channels or ch_list,
            }
            for s in sorted(segs, key=lambda x: (str(x.run_id), x.t0_s))
        ],
    }

    ds = AutonomyDataset(
        org_id=c.org.id,
        program_id=p.id,
        name=body.name,
        description=body.description,
        version=body.version,
        segment_ids=[str(s.id) for s in segs],
        channels=ch_list,
        sample_rate_hz=body.sample_rate_hz,
        manifest=manifest,
        created_by=c.user.id,
    )
    db.add(ds)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, f"dataset {body.name} {body.version} already exists") from None
    c.audit(
        db,
        "autonomy.dataset.create",
        "autonomy_dataset",
        ds.id,
        name=ds.name,
        version=ds.version,
        segments=len(segs),
    )
    db.commit()
    return _dataset_out(ds, p.name)


def _load_dataset(db: Session, c: Ctx, dataset_id: uuid.UUID) -> AutonomyDataset:
    ds = db.scalar(select(AutonomyDataset).where(AutonomyDataset.id == dataset_id, AutonomyDataset.org_id == c.org.id))
    if ds is None:
        raise HTTPException(404, "dataset not found")
    _member(db, c, ds.program_id)
    return ds


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    ds = _load_dataset(db, c, dataset_id)
    p = db.get(Program, ds.program_id)
    return _dataset_out(ds, p.name if p else "")


def _slice_dataset_records(db: Session, ds: AutonomyDataset) -> list[dict]:
    """Slice real ClickHouse samples for each segment in ds.manifest, preserving exact raw SHA-256 provenance."""
    manifest_segs = (ds.manifest or {}).get("segments", [])
    run_ids = {uuid.UUID(s["run_id"]) for s in manifest_segs}
    runs = {r.id: r for r in db.scalars(select(Run).where(Run.id.in_(run_ids)))} if run_ids else {}
    ch_by_run: dict[uuid.UUID, dict[str, Channel]] = {}
    for rid in run_ids:
        ch_by_run[rid] = {ch.name: ch for ch in db.scalars(select(Channel).where(Channel.run_id == rid))}

    records = []
    for entry in manifest_segs:
        rid = uuid.UUID(entry["run_id"])
        r = runs.get(rid)
        if r is None or r.t_start_ns is None:
            continue
        t0_s, t1_s = float(entry["t0_s"]), float(entry["t1_s"])
        t0_ns = r.t_start_ns + int(t0_s * 1e9)
        t1_ns = r.t_start_ns + int(t1_s * 1e9)
        want_channels = ds.channels or entry.get("channels") or sorted(ch_by_run.get(rid, {}))
        series: dict[str, dict] = {}
        for ch_name in want_channels:
            ch = ch_by_run.get(rid, {}).get(ch_name)
            if ch is None:
                continue
            t_ns, v = storage.fetch_channel(rid, ch.id)
            mask = (t_ns >= t0_ns) & (t_ns <= t1_ns)
            t_rel = (t_ns[mask] - r.t_start_ns) / 1e9
            vals = v[mask]
            if ds.sample_rate_hz and len(t_rel) >= 2:
                step = 1.0 / ds.sample_rate_hz
                grid = np.arange(max(t0_s, float(t_rel[0])), min(t1_s, float(t_rel[-1])) + 1e-9, step)
                if len(grid):
                    vals = np.interp(grid, t_rel, vals)
                    t_rel = grid
            series[ch_name] = {
                "unit": ch.unit,
                "t_s": [round(float(x), 6) for x in t_rel],
                "v": [float(x) for x in vals],
            }
        records.append(
            {
                "dataset_id": str(ds.id),
                "dataset": ds.name,
                "version": ds.version,
                "segment_id": entry["segment_id"],
                "run_id": str(rid),
                "raw_sha256": entry.get("raw_sha256") or r.sha256,
                "label": entry["label"],
                "split": entry["split"],
                "t0_s": t0_s,
                "t1_s": t1_s,
                "series": series,
            }
        )
    return records


@router.get("/datasets/{dataset_id}/export.json")
def export_dataset_json(dataset_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    ds = _load_dataset(db, c, dataset_id)
    records = _slice_dataset_records(db, ds)
    c.audit(db, "autonomy.dataset.export", "autonomy_dataset", ds.id, format="json", segments=len(records))
    db.commit()
    payload = json.dumps({"dataset": _dataset_out(ds), "segments": records}, default=str)
    fname = f"{ds.name}-{ds.version}.json".replace('"', "")
    return Response(
        payload,
        media_type="application/json",
        headers={"content-disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/datasets/{dataset_id}/export.jsonl")
def export_dataset_jsonl(dataset_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    ds = _load_dataset(db, c, dataset_id)
    records = _slice_dataset_records(db, ds)
    c.audit(db, "autonomy.dataset.export", "autonomy_dataset", ds.id, format="jsonl", segments=len(records))
    db.commit()
    fname = f"{ds.name}-{ds.version}.jsonl".replace('"', "")

    def _stream():
        for rec in records:
            yield json.dumps(rec, default=str) + "\n"

    return StreamingResponse(
        _stream(),
        media_type="application/x-ndjson",
        headers={"content-disposition": f'attachment; filename="{fname}"'},
    )
