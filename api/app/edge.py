"""Edge Agent API (P7): registered devices with signed requests, resumable chunked uploads.

A device holds an Ed25519 key pair; a program member registers its public key. Every agent request carries
  X-Device: <device_id>   X-Timestamp: <unix s>   X-Signature: base64(sign("METHOD\\nPATH\\nTS\\nsha256(body)"))
verified here against the registered key, within ±5 min (no replay of old requests). Files go up in chunks, each
with its own SHA-256; an interrupted upload resumes from the chunks already stored; the assembled file's SHA-256 must
match before it enters the normal ingest path (immutable raw object, dedupe, parse, checks, notify)."""

import base64
import hashlib
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import ingest, pipeline, storage, worker
from .access import _can_write, _program
from .auth import Ctx, ctx
from .db import get_db
from .models import AuditLog, ChunkedUpload, Device, Run

router = APIRouter()
SKEW_S = 300
MAX_CHUNK = 16 * 1024 * 1024
MAX_UPLOAD = 200 * 1024**3  # one recording; staging holds at most MAX_OPEN of these per user or device
MAX_OPEN = 10
STALE = timedelta(days=7)  # open uploads untouched this long are abandoned: chunks deleted


def device_id_of(public_key_hex: str) -> str:
    return hashlib.sha256(bytes.fromhex(public_key_hex)).hexdigest()[:16]


def signing_string(method: str, path: str, ts: str, body: bytes) -> bytes:
    return f"{method.upper()}\n{path}\n{ts}\n{hashlib.sha256(body).hexdigest()}".encode()


async def device(request: Request, db: Session = Depends(get_db)) -> Device:
    """The calling edge device, if its signature checks out against its registered key."""
    did, ts, sig = (request.headers.get(h, "") for h in ("x-device", "x-timestamp", "x-signature"))
    if not (did and ts and sig):
        raise HTTPException(401, "edge requests must be signed (X-Device, X-Timestamp, X-Signature)")
    try:
        if abs(time.time() - int(ts)) > SKEW_S:
            raise HTTPException(401, "request timestamp outside ±5 min: check the device clock")
    except ValueError:
        raise HTTPException(401, "bad X-Timestamp") from None
    d = db.scalar(select(Device).where(Device.device_id == did))
    if d is None or d.revoked_at is not None:
        raise HTTPException(401, "unknown or revoked device")
    body = await request.body()
    path = request.url.path
    root = request.scope.get("root_path", "")  # behind the proxy the agent signs the public path (/api/...)
    candidates = {path, root + path if root and not path.startswith(root) else path}
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(d.public_key))
        raw = base64.b64decode(sig)
    except ValueError:
        raise HTTPException(401, "bad signature encoding") from None
    for p in candidates:
        try:
            key.verify(raw, signing_string(request.method, p, ts, body))
            break
        except InvalidSignature:
            continue
    else:
        raise HTTPException(401, "signature does not match the registered device key")
    d.last_seen_at = datetime.now(UTC)
    return d


def _audit(db: Session, d: Device, request: Request, action: str, target_id, **detail):
    db.add(
        AuditLog(
            org_id=d.org_id,
            actor_sub=f"device:{d.device_id}",
            actor_email=d.name,
            action=action,
            target_type="upload",
            target_id=str(target_id),
            ip=request.client.host if request.client else "",
            detail=detail,
        )
    )


# ---------- people: register / list / revoke devices ----------


class DeviceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    public_key: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


def _dev_out(d: Device) -> dict:
    return {
        "id": d.id,
        "device_id": d.device_id,
        "name": d.name,
        "public_key": d.public_key,
        "last_seen_at": d.last_seen_at,
        "revoked_at": d.revoked_at,
        "created_at": d.created_at,
    }


@router.post("/programs/{program_id}/devices", status_code=201)
def register(program_id: uuid.UUID, body: DeviceIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    d = Device(
        org_id=c.org.id,
        program_id=p.id,
        name=body.name,
        public_key=body.public_key.lower(),
        device_id=device_id_of(body.public_key),
        created_by=c.user.id,
    )
    db.add(d)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "this device key is already registered") from None
    c.audit(db, "device.register", "device", d.id, device_id=d.device_id, name=d.name)
    db.commit()
    return _dev_out(d)


@router.get("/programs/{program_id}/devices")
def list_devices(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _program(db, c, program_id)
    q = select(Device).where(Device.program_id == p.id).order_by(Device.created_at.desc())
    out = []
    for d in db.scalars(q):
        ups = db.scalars(
            select(ChunkedUpload)
            .where(ChunkedUpload.device_id == d.id)
            .order_by(ChunkedUpload.updated_at.desc())
            .limit(10)
        )
        out.append(
            {
                **_dev_out(d),
                "uploads": [
                    {
                        "filename": u.filename,
                        "size": u.size,
                        "status": u.status,
                        "chunks": f"{len(u.received)}/{-(-u.size // u.chunk_size)}",
                        "run_id": u.run_id,
                        "updated_at": u.updated_at,
                    }
                    for u in ups
                ],
            }
        )
    return out


@router.post("/devices/{device_uuid}/revoke")
def revoke(device_uuid: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    d = db.scalar(select(Device).where(Device.id == device_uuid, Device.org_id == c.org.id))
    if d is None:
        raise HTTPException(404, "device not found")
    _can_write(c, _program(db, c, d.program_id)[1])
    d.revoked_at = d.revoked_at or datetime.now(UTC)
    c.audit(db, "device.revoke", "device", d.id, device_id=d.device_id)
    db.commit()
    return _dev_out(d)


# ---------- the agent ----------


@router.get("/edge/ping")
def ping(d: Device = Depends(device), db: Session = Depends(get_db)):
    """Link + identity check before a sync pass."""
    db.commit()
    return {"device_id": d.device_id, "name": d.name, "program_id": d.program_id}


class UploadIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=MAX_UPLOAD)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunk_size: int = Field(ge=64 * 1024, le=MAX_CHUNK)


def _up_out(u: ChunkedUpload) -> dict:
    return {
        "upload_id": u.id,
        "status": u.status,
        "received": sorted(u.received),
        "chunk_size": u.chunk_size,
        "chunks": -(-u.size // u.chunk_size),
        "run_id": u.run_id,
    }


@router.post("/edge/uploads")
def start_upload(body: UploadIn, request: Request, d: Device = Depends(device), db: Session = Depends(get_db)):
    """Start, or resume: the same file from the same device continues where it stopped."""
    run = db.scalar(select(Run).where(Run.program_id == d.program_id, Run.sha256 == body.sha256))
    if run is not None:  # already in the program (re-sent after a lost reply): nothing to send
        db.commit()
        return {"upload_id": None, "status": "complete", "received": [], "run_id": run.id, "duplicate": True}
    u = db.scalar(
        select(ChunkedUpload).where(
            ChunkedUpload.device_id == d.id, ChunkedUpload.sha256 == body.sha256, ChunkedUpload.status == "open"
        )
    )
    if u is None or u.chunk_size != body.chunk_size or u.size != body.size:
        _sweep_and_cap(db, ChunkedUpload.device_id == d.id)
        u = ChunkedUpload(
            org_id=d.org_id,
            program_id=d.program_id,
            device_id=d.id,
            filename=body.filename,
            size=body.size,
            sha256=body.sha256,
            chunk_size=body.chunk_size,
            received=[],
        )
        db.add(u)
        db.flush()
        _audit(db, d, request, "edge.upload.start", u.id, filename=body.filename, size=body.size, sha256=body.sha256)
    db.commit()
    return _up_out(u)


def _own(db: Session, d: Device, upload_id: uuid.UUID) -> ChunkedUpload:
    u = db.scalar(select(ChunkedUpload).where(ChunkedUpload.id == upload_id, ChunkedUpload.device_id == d.id))
    if u is None:
        raise HTTPException(404, "upload not found")
    return u


def _sweep_and_cap(db: Session, owner) -> None:
    """Drop abandoned open uploads (and their staged chunks); refuse a new one past MAX_OPEN per owner."""
    old = db.scalars(select(ChunkedUpload).where(ChunkedUpload.status == "open",
                                                 ChunkedUpload.updated_at < datetime.now(UTC) - STALE)).all()
    for u in old:
        storage.delete_chunks(f"{u.id}/")
        u.status = "abandoned"
    if db.scalar(select(func.count()).select_from(ChunkedUpload).where(owner, ChunkedUpload.status == "open")) \
            >= MAX_OPEN:
        db.commit()
        raise HTTPException(429, f"{MAX_OPEN} uploads already open: finish or wait for them first")


def _store_chunk(db: Session, u: ChunkedUpload, n: int, data: bytes, sha: str) -> dict:
    if u.status != "open":
        raise HTTPException(409, "upload already complete")
    chunks = -(-u.size // u.chunk_size)
    if not 0 <= n < chunks:
        raise HTTPException(422, f"chunk {n} out of range (0..{chunks - 1})")
    want = u.chunk_size if n < chunks - 1 else u.size - u.chunk_size * (chunks - 1)
    if len(data) != want:
        raise HTTPException(422, f"chunk {n} is {len(data)} bytes, expected {want}")
    if hashlib.sha256(data).hexdigest() != sha:
        raise HTTPException(422, f"chunk {n} SHA-256 mismatch: corrupted on the link, send it again")
    storage.put_chunk(f"{u.id}/{n:06d}", data)
    u.received = sorted({*u.received, n})
    u.updated_at = datetime.now(UTC)
    db.commit()
    return {"received": len(u.received), "chunks": chunks}


def _assemble(u: ChunkedUpload, tmp) -> str:
    """Write the stored chunks to tmp in order; returns the assembled file's SHA-256."""
    chunks = -(-u.size // u.chunk_size)
    if missing := sorted(set(range(chunks)) - set(u.received)):
        raise HTTPException(409, f"{len(missing)} chunks missing, first {missing[0]}")
    h = hashlib.sha256()
    for n in range(chunks):
        part = storage.get_chunk(f"{u.id}/{n:06d}")
        h.update(part)
        tmp.write(part)
    tmp.seek(0)
    return h.hexdigest()


@router.put("/edge/uploads/{upload_id}/chunks/{n}")
async def put_chunk(
    upload_id: uuid.UUID, n: int, request: Request, d: Device = Depends(device), db: Session = Depends(get_db)
):
    u = _own(db, d, upload_id)
    return _store_chunk(db, u, n, await request.body(), request.headers.get("x-chunk-sha256", ""))


@router.post("/edge/uploads/{upload_id}/complete")
def complete(upload_id: uuid.UUID, request: Request, d: Device = Depends(device), db: Session = Depends(get_db)):
    u = _own(db, d, upload_id)
    if u.status == "complete":
        return _up_out(u)
    with tempfile.TemporaryFile() as tmp:
        if _assemble(u, tmp) != u.sha256:
            raise HTTPException(422, "assembled file SHA-256 does not match: upload restarted")
        try:
            run, dup = ingest.store_run(
                db,
                org_id=d.org_id,
                program_id=d.program_id,
                user_id=d.created_by,
                filename=u.filename,
                fileobj=tmp,
                source={"edge_device": d.device_id, "device_name": d.name},
            )
        except ingest.IngestError as e:
            raise HTTPException(e.status, e.detail) from None
    u.status, u.run_id, u.updated_at = "complete", run.id, datetime.now(UTC)
    _audit(db, d, request, "edge.upload.complete", u.id, run=str(run.id), sha256=u.sha256, duplicate=dup)
    db.commit()
    storage.delete_chunks(f"{u.id}/")
    if not dup:
        worker.enqueue(run.id)
    return _up_out(u)


# ---------- people: resumable browser uploads (same chunk store, authenticated as the user) ----------

class UserUploadIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=MAX_UPLOAD)
    chunk_size: int = Field(ge=64 * 1024, le=MAX_CHUNK)
    last_modified: int = 0  # with filename + size, identifies "the same file" when the browser resumes
    name: str = Field("", max_length=200)
    test_points: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    mapping: dict | None = None  # Mapping Wizard result for a lab CSV


@router.post("/programs/{program_id}/uploads")
def start_user_upload(program_id: uuid.UUID, body: UserUploadIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Start, or resume: the same file (name, size, modified time) from the same user continues where it stopped."""
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    try:
        pipeline.check_points(db, p.id, body.test_points)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    opts = {"name": body.name, "mapping": body.mapping, "test_points": [str(t) for t in body.test_points],
            "last_modified": body.last_modified}
    for u in db.scalars(select(ChunkedUpload).where(
            ChunkedUpload.user_id == c.user.id, ChunkedUpload.program_id == p.id, ChunkedUpload.status == "open",
            ChunkedUpload.filename == body.filename, ChunkedUpload.size == body.size,
            ChunkedUpload.chunk_size == body.chunk_size)):
        if (u.opts or {}).get("last_modified") == body.last_modified:
            u.opts = opts  # latest choices (test points, mapping) win
            db.commit()
            return _up_out(u)
    _sweep_and_cap(db, ChunkedUpload.user_id == c.user.id)
    u = ChunkedUpload(org_id=c.org.id, program_id=p.id, user_id=c.user.id, filename=body.filename, size=body.size,
                      sha256="", chunk_size=body.chunk_size, received=[], opts=opts)
    db.add(u)
    db.flush()
    c.audit(db, "upload.start", "upload", u.id, program=str(p.id), filename=body.filename, size=body.size)
    db.commit()
    return _up_out(u)


def _mine(db: Session, c: Ctx, upload_id: uuid.UUID) -> ChunkedUpload:
    u = db.scalar(select(ChunkedUpload).where(ChunkedUpload.id == upload_id, ChunkedUpload.user_id == c.user.id,
                                              ChunkedUpload.org_id == c.org.id))
    if u is None:
        raise HTTPException(404, "upload not found")
    return u


@router.put("/uploads/{upload_id}/chunks/{n}")
async def put_user_chunk(upload_id: uuid.UUID, n: int, request: Request, c: Ctx = Depends(ctx),
                         db: Session = Depends(get_db)):
    if int(request.headers.get("content-length") or 0) > MAX_CHUNK:  # before reading it into memory
        raise HTTPException(413, f"a chunk is at most {MAX_CHUNK} bytes")
    u = _mine(db, c, upload_id)
    return _store_chunk(db, u, n, await request.body(), request.headers.get("x-chunk-sha256", ""))


@router.post("/uploads/{upload_id}/complete", status_code=201)
def complete_user_upload(upload_id: uuid.UUID, response: Response, dbc: UploadFile | None = File(None),
                         c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Assemble the chunks into one immutable raw upload; from here it is the normal ingest path."""
    from .main import _run_out

    u = _mine(db, c, upload_id)
    _can_write(c, _program(db, c, u.program_id)[1])  # membership may have changed since the upload started
    if u.status == "complete":
        return _run_out(db.get(Run, u.run_id), duplicate=True)
    o = u.opts or {}
    with tempfile.TemporaryFile() as tmp:
        u.sha256 = _assemble(u, tmp)
        try:
            run, dup = ingest.store_run(db, org_id=c.org.id, program_id=u.program_id, user_id=c.user.id,
                                        filename=u.filename, fileobj=tmp, name=o.get("name", ""),
                                        csv_mapping=o.get("mapping"),
                                        dbc_bytes=dbc.file.read() if dbc and dbc.filename else None)
        except ingest.IngestError as e:
            raise HTTPException(e.status, e.detail) from None
        except ValueError as e:
            raise HTTPException(422, f"invalid mapping: {e}") from None
    tps = [uuid.UUID(t) for t in o.get("test_points", [])]
    pipeline.link(db, u.program_id, run.id, tps, c.user.id)
    u.status, u.run_id, u.updated_at = "complete", run.id, datetime.now(UTC)
    if not dup:
        c.audit(db, "run.upload", "run", run.id, program=str(u.program_id), filename=u.filename, sha256=run.sha256,
                size=run.size_bytes, test_points=o.get("test_points", []), resumable=True, chunks=len(u.received))
    db.commit()
    storage.delete_chunks(f"{u.id}/")
    if not dup:
        worker.enqueue(run.id)
    elif tps:
        worker.enqueue(run.id, "refresh_run")
    if dup:
        response.status_code = 200
    return _run_out(run, duplicate=dup)
