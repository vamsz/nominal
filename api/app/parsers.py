"""File → channels. Each parser yields Channel(name, unit, t_ns int64[], v float64[])."""

import csv
import re
from collections.abc import Iterator
from datetime import datetime
from typing import NamedTuple

import numpy as np


class Channel(NamedTuple):
    name: str
    unit: str
    t_ns: np.ndarray
    v: np.ndarray


FORMATS = {".csv": "csv", ".ulg": "ulog"}
_UNIT = re.compile(r"^\s*(.*?)\s*[\[(]\s*([^\])]*)\s*[\])]\s*$")  # "alt [m]" or "alt (m)"


def detect(filename: str) -> str | None:
    ext = filename[filename.rfind("."):].lower() if "." in filename else ""
    return FORMATS.get(ext)


def parse(path: str, fmt: str) -> Iterator[Channel]:
    return {"csv": parse_csv, "ulog": parse_ulog}[fmt](path)


def _time_ns(cell: str) -> int:
    try:
        return round(float(cell) * 1e9)  # seconds (relative or unix)
    except ValueError:
        dt = datetime.fromisoformat(cell.replace("Z", "+00:00"))
        return int(dt.timestamp()) * 1_000_000_000 + dt.microsecond * 1000


def parse_csv(path: str) -> Iterator[Channel]:
    """First column = time (seconds or ISO-8601). Other columns = numeric channels; blanks skipped."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = csv.reader(f)
        header = next(rows)
        t, cols = [], [[] for _ in header[1:]]
        for lineno, row in enumerate(rows, start=2):
            if not row:
                continue
            try:
                t.append(_time_ns(row[0]))
            except ValueError:
                raise ValueError(f"line {lineno}: bad time value {row[0]!r}") from None
            for i, col in enumerate(cols):
                cell = row[i + 1].strip() if i + 1 < len(row) else ""
                try:
                    col.append(float(cell) if cell else np.nan)
                except ValueError:
                    col.append(np.nan)  # non-numeric cell (e.g. a mode string) — not a plottable sample
    t_ns = np.asarray(t, dtype=np.int64)
    for h, col in zip(header[1:], cols, strict=True):
        v = np.asarray(col, dtype=np.float64)
        ok = ~np.isnan(v)
        if not ok.any():
            continue
        m = _UNIT.match(h)
        yield Channel(m.group(1) if m else h.strip(), m.group(2) if m else "", t_ns[ok], v[ok])


def parse_ulog(path: str) -> Iterator[Channel]:
    """PX4 ULog: one channel per numeric field per topic instance. Time = boot-relative µs → ns."""
    from pyulog import ULog

    log = ULog(path)
    for d in log.data_list:
        topic = d.name if d.multi_id == 0 else f"{d.name}_{d.multi_id}"
        t_ns = d.data["timestamp"].astype(np.int64) * 1000
        for field, values in d.data.items():
            if field == "timestamp" or field.startswith("_padding") or values.dtype.kind not in "biuf":
                continue
            yield Channel(f"{topic}.{field}", "", t_ns, values.astype(np.float64))
