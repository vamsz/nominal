"""Video Sync: a run's videos, played on the run timeline next to the plots.

A GoPro MP4 run *is* its own video (telemetry and frames share one clock, offset 0). Any run can also get range or
onboard camera videos attached, aligned with a manual offset (run time in s at the video's first frame). Videos are
immutable raw objects like every upload. A <video> element can't send a bearer token, so listing a run's videos
hands out short-lived HMAC-signed links; /media/{token} streams with HTTP Range so scrubbing is frame-accurate."""

import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from . import storage
from .access import _can_write, _run
from .auth import Ctx, ctx
from .db import get_db

router = APIRouter()
LINK_TTL_S = 6 * 3600
TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm"}  # browser-playable
# ponytail: signing key derived from a secret the API already has; a dedicated MEDIA_SECRET if keys must rotate apart
_KEY = hmac.new(os.environ.get("MINIO_ROOT_PASSWORD", "").encode() or os.urandom(32), b"redline-media-link",
                hashlib.sha256).digest()


def run_videos(r) -> list[dict]:
    meta = r.meta or {}
    out = []
    if r.format == "gopro" and r.object_key:
        out.append({"key": r.object_key, "filename": r.filename, "size": r.size_bytes, "sha256": r.sha256,
                    "offset_s": meta.get("video_offset_s", 0.0), "source": "camera telemetry file"})
    if (v := meta.get("video")) and r.format == "mpegts":  # remuxed from the TS by the worker
        out.append({**v, "offset_s": meta.get("video_offset_s", v["offset_s"])})
    return out + list(meta.get("videos", []))


def sign(key: str, size: int, ctype: str, now: float | None = None) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"k": key, "s": size, "c": ctype,
                                                "e": int((now or time.time()) + LINK_TTL_S)}).encode()).decode()
    mac = base64.urlsafe_b64encode(hmac.new(_KEY, body.encode(), hashlib.sha256).digest()[:24]).decode()
    return f"{body}.{mac}"


def verify(token: str, now: float | None = None) -> dict:
    body, _, mac = token.partition(".")
    good = base64.urlsafe_b64encode(hmac.new(_KEY, body.encode(), hashlib.sha256).digest()[:24]).decode()
    if not hmac.compare_digest(mac, good):
        raise HTTPException(403, "invalid media link")
    d = json.loads(base64.urlsafe_b64decode(body))
    if d["e"] < (now or time.time()):
        raise HTTPException(403, "media link expired; reopen the run")
    return d


def _out(i: int, v: dict) -> dict:
    ctype = TYPES.get(os.path.splitext(v["filename"])[1].lower(), "video/mp4")
    return {"index": i, "filename": v["filename"], "size": v["size"], "sha256": v["sha256"], "offset_s": v["offset_s"],
            "source": v.get("source", ""), "url": f"/media/{sign(v['key'], v['size'], ctype)}"}


@router.get("/runs/{run_id}/videos")
def list_videos(run_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, _ = _run(db, c, run_id)
    return [_out(i, v) for i, v in enumerate(run_videos(r))]


@router.post("/runs/{run_id}/videos", status_code=201)
def attach_video(run_id: uuid.UUID, file: UploadFile = File(...), offset_s: float = Form(0.0),
                 c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    name = os.path.basename(file.filename or "video.mp4")
    ext = os.path.splitext(name)[1].lower()
    head = file.file.read(16)
    file.file.seek(0)
    if ext not in TYPES or not (head[4:8] == b"ftyp" or head[:4] == b"\x1a\x45\xdf\xa3"):  # MP4/MOV or WebM magic
        raise HTTPException(415, "video must be MP4 (H.264), MOV or WebM so every browser can play it offline")
    h, size = hashlib.sha256(), 0
    while chunk := file.file.read(8 * 1024 * 1024):
        h.update(chunk)
        size += len(chunk)
    file.file.seek(0)
    sha = h.hexdigest()
    vids = list((r.meta or {}).get("videos", []))
    if any(v["sha256"] == sha for v in vids):
        raise HTTPException(409, "this video is already attached to the run")
    key = f"{r.org_id}/{r.program_id}/{r.id}/video/{sha[:16]}_{re.sub(r'[^A-Za-z0-9._-]', '_', name)}"
    storage.put_raw(key, file.file, size, sha)
    vids.append({"key": key, "filename": name, "size": size, "sha256": sha, "offset_s": offset_s, "source": "attached"})
    r.meta = {**(r.meta or {}), "videos": vids}
    c.audit(db, "video.attach", "run", r.id, filename=name, sha256=sha, size=size, offset_s=offset_s)
    db.commit()
    return _out(len(run_videos(r)) - 1, vids[-1])


class OffsetIn(BaseModel):
    offset_s: float


@router.patch("/runs/{run_id}/videos/{index}")
def set_offset(run_id: uuid.UUID, index: int, body: OffsetIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Align a video to the run: offset_s = run time (s from the run start) of the video's first frame."""
    r, role = _run(db, c, run_id)
    _can_write(c, role)
    vids = run_videos(r)
    if not 0 <= index < len(vids):
        raise HTTPException(404, "video not found")
    meta = dict(r.meta or {})
    own = 1 if r.format == "gopro" or (r.format == "mpegts" and meta.get("video")) else 0
    if index < own:
        meta["video_offset_s"] = body.offset_s
    else:
        attached = [dict(v) for v in meta.get("videos", [])]
        attached[index - own]["offset_s"] = body.offset_s
        meta["videos"] = attached
    r.meta = meta
    c.audit(db, "video.offset", "run", r.id, index=index, offset_s=body.offset_s)
    db.commit()
    return _out(index, run_videos(r)[index])


@router.get("/media/{token}")
def media(token: str, request: Request):
    """Range-capable stream of a signed raw object (no bearer: the link itself is the short-lived grant)."""
    d = verify(token)
    size, rng = d["s"], request.headers.get("range", "")
    start, end = 0, size - 1
    if m := re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip()):
        if m.group(1):
            start = int(m.group(1))
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        elif m.group(2):  # suffix range: last N bytes
            start = max(0, size - int(m.group(2)))
    if start > end or start >= size:
        raise HTTPException(416, "range not satisfiable")
    obj = storage.minio().get_object(storage.RAW_BUCKET, d["k"], offset=start, length=end - start + 1)

    def body():
        try:
            yield from obj.stream(256 * 1024)
        finally:
            obj.close()
            obj.release_conn()

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1),
               "Cache-Control": "private, max-age=3600"}
    if rng:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(body(), status_code=206 if rng else 200, media_type=d["c"], headers=headers)
