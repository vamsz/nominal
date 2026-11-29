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


# PX4 uORB naming conventions → units (ULog itself carries no units).
_PX4_SUFFIX = [("_m_s2", "m/s²"), ("_m_s", "m/s"), ("_rad_s", "rad/s"), ("_rad", "rad"), ("_deg", "deg"),
               ("_mah", "mAh"), ("_wh", "Wh"), ("_hpa", "hPa"), ("_pa", "Pa"), ("_hz", "Hz"), ("_us", "µs"),
               ("_ms", "ms"), ("_v", "V"), ("_a", "A"), ("_w", "W"), ("_c", "°C"), ("_m", "m"), ("_s", "s"),
               ("_ga", "Ga"), ("_percent", "%")]
_PX4_EXACT = {"x": "m", "y": "m", "z": "m", "vx": "m/s", "vy": "m/s", "vz": "m/s", "ax": "m/s²", "ay": "m/s²",
              "az": "m/s²", "lat": "deg", "lon": "deg", "alt": "m", "alt_ellipsoid": "m", "dist_bottom": "m",
              "roll": "rad", "pitch": "rad", "yaw": "rad", "heading": "rad", "temperature": "°C", "eph": "m",
              "epv": "m", "rollspeed": "rad/s", "pitchspeed": "rad/s", "yawspeed": "rad/s", "ref_lat": "deg",
              "ref_lon": "deg", "ref_alt": "m", "gyro_rad": "rad/s", "baro_alt_meter": "m", "baro_temp_celcius": "°C",
              "delta_z": "m", "delta_vz": "m/s"}


def px4_unit(field: str) -> str:
    base = field.split("[")[0]
    if base in _PX4_EXACT:
        return _PX4_EXACT[base]
    return next((u for suf, u in _PX4_SUFFIX if base.endswith(suf)), "")


def parse_ulog(path: str) -> Iterator[Channel]:
    """PX4 ULog: one channel per numeric field per topic instance. Time = boot-relative µs → ns."""
    from pyulog import ULog

    log = ULog(path)
    for d in log.data_list:
        topic = d.name if d.multi_id == 0 else f"{d.name}_{d.multi_id}"
        t_ns = d.data["timestamp"].astype(np.int64) * 1000
        for field, values in d.data.items():
            if ("timestamp" in field or field.startswith("_padding") or values.dtype.kind not in "biuf"):
                continue  # timestamp_sample, ref_timestamp…: time bookkeeping, not signals
            yield Channel(f"{topic}.{field}", px4_unit(field), t_ns, values.astype(np.float64))
        yield from _px4_derived(d.name, topic, d.data, t_ns)


def _euler_deg(q: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Hamilton quaternion (w, x, y, z) rows → roll, pitch, yaw in degrees (ZYX, PX4 convention)."""
    w, x, y, z = q.T
    roll = np.arctan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    pitch = np.arcsin(np.clip(2 * (w * y - z * x), -1, 1))
    yaw = np.arctan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    return np.degrees(roll), np.degrees(pitch), np.degrees(yaw)


def _px4_derived(name: str, topic: str, data: dict, t_ns: np.ndarray) -> Iterator[Channel]:
    """The engineering views PX4 Flight Review plots: attitude and body rates in degrees, estimate vs setpoint.
    Derived from the logged signals; raw fields stay untouched next to them."""
    axes = ("roll", "pitch", "yaw")
    if name in ("vehicle_attitude", "vehicle_attitude_setpoint"):
        k = "q" if "q[0]" in data else "q_d" if "q_d[0]" in data else None
        if k:
            q = np.column_stack([data[f"{k}[{i}]"] for i in range(4)]).astype(np.float64)
            for a, v in zip(axes, _euler_deg(q), strict=True):
                yield Channel(f"{topic}.{a}_deg", "deg", t_ns, v)
        elif "roll_body" in data:  # older PX4 setpoints are Euler already (rad)
            for a in axes:
                yield Channel(f"{topic}.{a}_deg", "deg", t_ns, np.degrees(data[f"{a}_body"].astype(np.float64)))
    elif name == "vehicle_angular_velocity" and "xyz[0]" in data:
        for i, a in enumerate(axes):
            yield Channel(f"{topic}.{a}_rate_deg", "deg/s", t_ns, np.degrees(data[f"xyz[{i}]"].astype(np.float64)))
    elif name == "vehicle_rates_setpoint" and "roll" in data:
        for a in axes:
            yield Channel(f"{topic}.{a}_rate_deg", "deg/s", t_ns, np.degrees(data[a].astype(np.float64)))


def metadata(path: str, fmt: str) -> dict:
    """Vehicle/firmware info, logged events (warnings, errors, mode changes) and UTC offset when known."""
    if fmt != "ulog":
        return {}
    from pyulog import ULog

    log = ULog(path)
    keep = ("sys_name", "ver_hw", "ver_hw_subtype", "ver_sw", "ver_sw_branch", "ver_sw_release", "sys_os_name",
            "sys_os_ver", "sys_uuid", "sys_mcu", "sys_toolchain", "sys_airframe")
    info = {k: str(v) for k, v in log.msg_info_dict.items() if k in keep}
    msgs = list(log.logged_messages)
    for tagged in getattr(log, "logged_messages_tagged", {}).values():
        msgs.extend(tagged)
    events = sorted(({"t_ns": int(m.timestamp) * 1000, "level": m.log_level_str(), "text": m.message.strip()}
                     for m in msgs), key=lambda e: e["t_ns"])[:500]
    meta = {"info": info, "events": events, "params": len(log.initial_parameters)}
    for d in log.data_list:  # GPS gives wall-clock → absolute start time of the log
        u = d.data.get("time_utc_usec") if d.name in ("vehicle_gps_position", "sensor_gps") else None
        if u is not None and (u > 0).any():
            i = int(np.flatnonzero(u > 0)[0])
            meta["utc_offset_ns"] = int(u[i]) * 1000 - int(d.data["timestamp"][i]) * 1000
            break
    return meta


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
