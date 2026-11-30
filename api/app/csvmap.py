"""Mapping Wizard: any lab's CSV/TXT export → channels. The wizard guesses the layout from the first bytes (delimiter,
header, rows-vs-columns, time column + format, names + units), the engineer corrects it once, and it is saved as a
lab template; the next file with the same layout signature is mapped automatically on every ingest path.

Real layouts this handles (testdata/real): SNU Hanaro static-fire DAQ exports — a headerless *transposed* thrust log
(row 1 = time s, row 2 = amplifier volts) and a ';'-separated pressure logger with local datetimes."""

import csv
import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .access import _can_write, _program
from .auth import Ctx, ctx
from .db import get_db
from .models import CsvTemplate

router = APIRouter()
_UNIT = re.compile(r"^\s*(.*?)\s*[\[(]\s*([^\])]*)\s*[\])]\s*$")  # "Pressure (Bar)" / "alt [m]"
_TIMEY = re.compile(r"(^t$|time|date|stamp|^ts$|epoch|zeit|시간)", re.I)
HEAD = 4 * 1024 * 1024  # bytes peeked for layout + signature (same on preview and every ingest path)
LINE = 16 * 1024  # ...of which the first 16 KB per line: a transposed export has 600 KB lines
TIME_SCALE = {"s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1.0}


class ColMap(BaseModel):
    index: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=200)
    unit: str = Field("", max_length=32)
    scale: float = 1.0   # calibration: engineering value = raw * scale + offset (e.g. load cell N per V)
    offset: float = 0.0


class CsvMapping(BaseModel):
    delimiter: str = Field(",", min_length=1, max_length=2)
    header: bool = True
    orientation: Literal["columns", "rows"] = "columns"
    time_index: int = Field(0, ge=0)
    time_format: Literal["s", "ms", "us", "ns", "datetime"] = "s"
    utc_offset_min: int = Field(0, ge=-14 * 60, le=14 * 60)  # logger clock zone for datetimes without one
    columns: list[ColMap] = Field(min_length=1, max_length=2000)


def _num(cell: str) -> bool:
    try:
        float(cell)
        return True
    except ValueError:
        return False


def _dt(cell: str) -> datetime | None:
    try:
        return datetime.fromisoformat(cell.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _lines(head: bytes) -> list[str]:
    raw = head.split(b"\n")
    if len(head) >= HEAD and len(raw) > 1 and len(raw[-1]) < LINE:
        raw = raw[:-1]  # last line cut mid-way by the peek
    out = []
    for i, b in enumerate(raw[:60]):
        if len(b) > LINE:  # keep whole cells only: cut at the last delimiter inside the first 16 KB
            b = b[:max(b.rfind(d, 0, LINE) for d in (b",", b";", b"\t", b"|"))]
        s = b.decode("utf-8-sig" if i == 0 else "utf-8", errors="replace").strip("\r")
        if s.strip():
            out.append(s)
    return out


def _split(line: str, delim: str, limit: int | None = None) -> list[str]:
    cells = next(csv.reader([line], delimiter=delim)) if line else []
    return cells[:limit] if limit else cells


def signature(m_or_guess: dict, header_cells: list[str]) -> str:
    key = f"{m_or_guess['orientation']}|{m_or_guess['delimiter']}|" + (
        "|".join(c.strip().lower() for c in header_cells) if m_or_guess["header"] else f"n={len(header_cells)}")
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def guess(head: bytes) -> dict:
    """Best guess of the layout + a sample table, from the first bytes of the file."""
    lines = _lines(head)
    if not lines:
        raise ValueError("file is empty")
    first = lines[0]
    delim = max([",", ";", "\t", "|"], key=lambda d: first.count(d))
    n_first = first.count(delim) + 1
    rows = len(lines) <= 12 and n_first > 50  # a few very long lines: one series per line (transposed export)
    if rows:
        series = [_split(ln, delim, 400) for ln in lines]
        header = not all(_num(s[0]) or _dt(s[0]) for s in series)
        names = [s[0] if header else f"row {i + 1}" for i, s in enumerate(series)]
        data = [s[1:] if header else s for s in series]
        sample = [list(r) for r in zip(*[d[:8] for d in data], strict=False)]
    else:
        table = [_split(ln, delim) for ln in lines[:40]]
        header = not all(_num(c) or _dt(c) or not c.strip() for c in table[0])
        names = table[0] if header else [f"column {i + 1}" for i in range(len(table[0]))]
        data_rows = table[1:] if header else table
        data = [[r[i] if i < len(r) else "" for r in data_rows] for i in range(len(names))]
        sample = [r[:len(names)] for r in data_rows[:8]]
    t_idx = next((i for i, n in enumerate(names) if header and _TIMEY.search(n)), 0)
    t_cells = [c for c in data[t_idx][:20] if c.strip()] if t_idx < len(data) else []
    fmt = "s"
    if t_cells and _dt(t_cells[0]) and not _num(t_cells[0]):
        fmt = "datetime"
    elif t_cells and all(_num(c) for c in t_cells):
        v = abs(float(t_cells[0]))
        fmt = "ns" if v > 1e17 else "us" if v > 1e14 else "ms" if v > 1e11 else "s"  # epoch magnitudes
    cols = []
    for i, n in enumerate(names):
        if i == t_idx:
            continue
        vals = [c for c in data[i][:20] if c.strip()] if i < len(data) else []
        if vals and not any(_num(c) for c in vals):
            continue  # text column (status strings): not a signal
        m = _UNIT.match(n) if header else None
        cols.append({"index": i, "name": (m.group(1) if m else n).strip() or f"column {i + 1}",
                     "unit": (m.group(2).strip() if m else ""), "scale": 1.0, "offset": 0.0})
    g = {"delimiter": delim, "header": header, "orientation": "rows" if rows else "columns", "time_index": t_idx,
         "time_format": fmt, "utc_offset_min": 0, "columns": cols}
    tz_known = fmt != "datetime" or (_dt(t_cells[0]) or datetime.now()).tzinfo is not None
    # the built-in reader copes on its own only with the plain layout: ',' + header, time first, s or ISO with zone
    auto_ok = delim == "," and header and not rows and t_idx == 0 and fmt in ("s", "datetime") and tz_known
    return {"mapping": g, "names": names, "sample": sample, "signature": signature(g, names), "auto_ok": auto_ok}


def _time_ns(cells: list[str], m: CsvMapping) -> np.ndarray:
    """float64 ns (NaN = unreadable). ponytail: float64 ⇒ ~256 ns resolution at epoch times; fine below ~1 MHz."""
    if m.time_format != "datetime":
        return _floats(cells) * TIME_SCALE[m.time_format]
    out = np.full(len(cells), np.nan)
    shift = timedelta(minutes=m.utc_offset_min)
    for i, c in enumerate(cells):
        d = _dt(c) if c.strip() else None
        if d is not None:
            d = d.astimezone(UTC) if d.tzinfo else (d - shift).replace(tzinfo=UTC)  # logger local clock → UTC
            out[i] = int(d.timestamp()) * 1e9 + d.microsecond * 1e3
    return out


def _floats(cells: list[str]) -> np.ndarray:
    out = np.empty(len(cells))
    for i, c in enumerate(cells):
        try:
            out[i] = float(c)
        except ValueError:
            out[i] = np.nan
    return out


def parse_mapped(path: str, mapping: dict):
    """Channels from a CSV/TXT with an explicit mapping (wizard or lab template)."""
    from .parsers import Channel

    m = CsvMapping.model_validate(mapping)
    with open(path, newline="", encoding="utf-8-sig") as f:
        if m.orientation == "rows":
            series = [next(csv.reader([ln], delimiter=m.delimiter)) for ln in f.read().splitlines() if ln.strip()]
            if m.header:
                series = [s[1:] for s in series]
        else:
            rows = [r for r in csv.reader(f, delimiter=m.delimiter) if r]
            if m.header:
                rows = rows[1:]
            width = max(len(r) for r in rows) if rows else 0
            series = [[r[i] if i < len(r) else "" for r in rows] for i in range(width)]
    if m.time_index >= len(series):
        raise ValueError(f"time column {m.time_index + 1} not in file ({len(series)} columns)")
    t = _time_ns(series[m.time_index], m)
    for c in m.columns:
        if c.index >= len(series) or c.index == m.time_index:
            continue
        v = _floats(series[c.index][:len(t)]) * c.scale + c.offset
        n = min(len(t), len(v))
        ok = np.isfinite(t[:n]) & np.isfinite(v[:n])
        if ok.any():
            yield Channel(c.name, c.unit, t[:n][ok].astype(np.int64), v[:n][ok])


def match_template(db: Session, org_id: uuid.UUID, program_id: uuid.UUID, head: bytes) -> CsvTemplate | None:
    try:
        sig = guess(head)["signature"]
    except ValueError:
        return None
    return db.scalar(select(CsvTemplate).where(
        CsvTemplate.org_id == org_id, CsvTemplate.signature == sig,
        or_(CsvTemplate.program_id == program_id, CsvTemplate.program_id.is_(None)))
        .order_by(CsvTemplate.program_id.is_(None), CsvTemplate.created_at.desc()))


# ---------- API ----------

@router.post("/programs/{program_id}/csv/preview")
async def preview(program_id: uuid.UUID, file: UploadFile = File(...), c: Ctx = Depends(ctx),
                  db: Session = Depends(get_db)):
    """First bytes (≤ 4 MB) → guessed mapping + sample + the lab template that would apply (nothing is stored)."""
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    head = await file.read(HEAD)
    try:
        g = guess(head)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    t = match_template(db, c.org.id, p.id, head)
    g["template"] = {"id": t.id, "name": t.name, "mapping": t.mapping} if t else None
    return g


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    signature: str = Field(min_length=8, max_length=64)
    mapping: CsvMapping


def _tpl_out(t: CsvTemplate):
    return {"id": t.id, "name": t.name, "signature": t.signature, "mapping": t.mapping, "program_id": t.program_id,
            "created_at": t.created_at}


@router.get("/programs/{program_id}/csv-templates")
def list_templates(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _program(db, c, program_id)
    q = select(CsvTemplate).where(CsvTemplate.org_id == c.org.id,
                                  or_(CsvTemplate.program_id == p.id, CsvTemplate.program_id.is_(None)))
    return [_tpl_out(t) for t in db.scalars(q.order_by(CsvTemplate.name))]


@router.post("/programs/{program_id}/csv-templates", status_code=201)
def create_template(program_id: uuid.UUID, body: TemplateIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    if db.scalar(select(CsvTemplate.id).where(CsvTemplate.program_id == p.id, CsvTemplate.name == body.name)):
        raise HTTPException(409, "a template with this name exists in the program")
    t = CsvTemplate(org_id=c.org.id, program_id=p.id, name=body.name, signature=body.signature,
                    mapping=body.mapping.model_dump(), created_by=c.user.id)
    db.add(t)
    db.flush()
    c.audit(db, "csv_template.create", "csv_template", t.id, name=t.name, program=str(p.id))
    db.commit()
    return _tpl_out(t)


@router.delete("/programs/{program_id}/csv-templates/{template_id}", status_code=204)
def delete_template(program_id: uuid.UUID, template_id: uuid.UUID, c: Ctx = Depends(ctx),
                    db: Session = Depends(get_db)):
    p, role = _program(db, c, program_id)
    _can_write(c, role)
    t = db.scalar(select(CsvTemplate).where(CsvTemplate.id == template_id, CsvTemplate.program_id == p.id))
    if t is None:
        raise HTTPException(404, "template not found")
    c.audit(db, "csv_template.delete", "csv_template", t.id, name=t.name)
    db.delete(t)
    db.commit()

