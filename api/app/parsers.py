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


FORMATS = {".csv": "csv", ".ulg": "ulog", ".tlog": "tlog", ".log": "candump", ".blf": "blf"}
NEEDS_DBC = {"candump", "blf"}
_UNIT = re.compile(r"^\s*(.*?)\s*[\[(]\s*([^\])]*)\s*[\])]\s*$")  # "alt [m]" or "alt (m)"


def detect(filename: str) -> str | None:
    ext = filename[filename.rfind("."):].lower() if "." in filename else ""
    return FORMATS.get(ext)


def parse(path: str, fmt: str, dbc_path: str | None = None) -> Iterator[Channel]:
    if fmt in NEEDS_DBC:
        return parse_can(path, dbc_path)
    return {"csv": parse_csv, "ulog": parse_ulog, "tlog": parse_tlog}[fmt](path)


class _Acc:
    """Accumulates (t, v) per channel for record-oriented formats (MAVLink, CAN)."""

    def __init__(self):
        self.data: dict[str, tuple[list[int], list[float]]] = {}
        self.units: dict[str, str] = {}

    def add(self, name: str, unit: str, t_ns: int, v):
        if isinstance(v, bool) or not isinstance(v, int | float):
            return  # strings, arrays, enums-as-text: not plottable samples
        ts, vs = self.data.setdefault(name, ([], []))
        ts.append(t_ns)
        vs.append(float(v))
        self.units.setdefault(name, unit)

    def channels(self) -> Iterator[Channel]:
        for name, (ts, vs) in self.data.items():
            yield Channel(name, self.units[name], np.asarray(ts, dtype=np.int64), np.asarray(vs, dtype=np.float64))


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


def parse_tlog(path: str) -> Iterator[Channel]:
    """MAVLink .tlog (QGC/MAVProxy): wall-clock µs per packet. Channel = MESSAGE.field (sysN. prefix if not sys 1)."""
    from pymavlink import mavutil

    log, acc = mavutil.mavlink_connection(path, robust_parsing=True), _Acc()
    try:
        while (m := log.recv_match()) is not None:
            kind = m.get_type()
            if kind == "BAD_DATA":
                continue
            prefix = "" if m.get_srcSystem() == 1 else f"sys{m.get_srcSystem()}."
            t_ns = round(m._timestamp * 1e9)
            units = getattr(m, "fieldunits_by_name", {})
            for field in m.get_fieldnames():
                acc.add(f"{prefix}{kind}.{field}", units.get(field) or "", t_ns, getattr(m, field))
    finally:
        log.close()  # pymavlink keeps the file open otherwise (leaks an fd; blocks temp cleanup on Windows)
    return acc.channels()


def parse_can(path: str, dbc_path: str | None) -> Iterator[Channel]:
    """CAN log (candump -l .log or Vector .blf) decoded with a DBC. Channel = Message.Signal, unit from DBC."""
    import can
    import cantools

    if not dbc_path:
        raise ValueError("CAN logs need a DBC file to decode signals")
    db, acc = cantools.database.load_file(dbc_path), _Acc()
    with can.LogReader(path) as frames:
        for frame in frames:
            if frame.is_error_frame or frame.is_remote_frame:
                continue
            try:
                msg = db.get_message_by_frame_id(frame.arbitration_id)
                decoded = msg.decode(frame.data, decode_choices=False)
            except (KeyError, ValueError, cantools.database.DecodeError):
                continue  # frame not in DBC, or wrong length
            t_ns = round(frame.timestamp * 1e9)
            for sig, v in decoded.items():
                acc.add(f"{msg.name}.{sig}", msg.get_signal_by_name(sig).unit or "", t_ns, v)
    return acc.channels()
