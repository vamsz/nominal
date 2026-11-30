"""Maritime telemetry format parsers: Sea-Bird .cnv CTD, Triton .xtf Sonar, NMEA 2000 (canboat JSON / Actisense .n2k).

All parsers use Python standard library + numpy only (air-gapped, zero external decoder dependencies) and yield
Channel(name, unit, t_ns, v) tuples compatible with REDline's ingest pipeline.
"""

from __future__ import annotations

import json
import math
import re
import struct
from collections.abc import Iterator
from datetime import UTC, datetime

import numpy as np

from .parsers import Channel, _Acc

# ==================== Sea-Bird .cnv CTD ====================

_CNV_NAME = re.compile(r"^#\s*name\s+(\d+)\s*=\s*([^:\s]+)\s*:\s*(.*)$")
_CNV_UNIT = re.compile(r"\[([^\]]+)\]\s*$")
_CNV_NMEA_LL = re.compile(r"^\*\s*NMEA\s+(Latitude|Longitude)\s*=\s*(\d+)\s+([0-9.]+)\s*([NSEW])", re.I)
_CNV_HEADER_KV = re.compile(r"^\*{1,2}\s*(Ship|Vessel|Cruise|Station|Operator|Platform)\s*[:=]\s*(.+)$", re.I)
_CNV_INTERVAL = re.compile(r"^#\s*interval\s*=\s*(\w+)\s*:\s*([0-9.eE+-]+)", re.I)

_CNV_CANONICAL: dict[str, tuple[str, str]] = {
    "prdM": ("cnv.pressure_db", "dbar"),
    "prDM": ("cnv.pressure_db", "dbar"),
    "pr": ("cnv.pressure_db", "dbar"),
    "depSM": ("cnv.depth_m", "m"),
    "depFM": ("cnv.depth_m", "m"),
    "t090C": ("cnv.temperature_c", "°C"),
    "t068C": ("cnv.temperature_c", "°C"),
    "tv290C": ("cnv.temperature_c", "°C"),
    "t190C": ("cnv.temperature_2_c", "°C"),
    "t168C": ("cnv.temperature_2_c", "°C"),
    "potemp090C": ("cnv.potential_temp_c", "°C"),
    "potemp190C": ("cnv.potential_temp_2_c", "°C"),
    "c0S/m": ("cnv.conductivity_s_m", "S/m"),
    "c1S/m": ("cnv.conductivity_2_s_m", "S/m"),
    "c0mS/cm": ("cnv.conductivity_ms_cm", "mS/cm"),
    "sal00": ("cnv.salinity_psu", "PSU"),
    "sal11": ("cnv.salinity_2_psu", "PSU"),
    "sbeox0ML/L": ("cnv.oxygen_ml_l", "ml/L"),
    "sbeox0Mm/Kg": ("cnv.oxygen_umol_kg", "µmol/kg"),
    "sbeox0V": ("cnv.oxygen_v", "V"),
    "svCM": ("cnv.sound_velocity_m_s", "m/s"),
    "svWM": ("cnv.sound_velocity_m_s", "m/s"),
    "avgsvCM": ("cnv.avg_sound_velocity_m_s", "m/s"),
    "sigma-t00": ("cnv.density_sigma_t", "kg/m³"),
    "sigma-e00": ("cnv.density_sigma_e", "kg/m³"),
    "flCUVA": ("cnv.fluorescence", "µg/L"),
    "flECO-AFL": ("cnv.fluorescence", "mg/m³"),
    "par": ("cnv.par", ""),
}


def _unesco_depth(p_db: np.ndarray, lat_deg: float = 45.0) -> np.ndarray:
    """Fofonoff & Millard (UNESCO 1983) seawater pressure [dbar] → depth [m]."""
    sin2 = math.sin(math.radians(lat_deg)) ** 2
    g = 9.780318 * (1.0 + (5.2788e-3 + 2.36e-5 * sin2) * sin2) + 1.092e-6 * p_db
    num = (((-1.82e-15 * p_db + 2.279e-10) * p_db - 2.2512e-5) * p_db + 9.72659) * p_db
    return num / g


def _parse_cnv_start(raw: str) -> datetime | None:
    s = raw.split("[", 1)[0].strip()
    for fmt in ("%b %d %Y %H:%M:%S", "%B %d %Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d %b %Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _read_cnv_header_and_rows(path: str) -> tuple[dict, list[tuple[int, str, str]], list[list[float]]]:
    info: dict = {}
    cols: list[tuple[int, str, str]] = []
    rows: list[list[float]] = []
    bad_flag = -9.990e-29
    in_data = False
    with open(path, encoding="latin-1") as f:
        for line in f:
            s = line.strip()
            if not in_data:
                if s == "*END*":
                    in_data = True
                    continue
                if m := _CNV_NAME.match(s):
                    idx, short, rest = int(m.group(1)), m.group(2), m.group(3)
                    unit = ""
                    if um := _CNV_UNIT.search(rest.split(", lat =")[0]):
                        unit = um.group(1).strip()
                    if "lat =" in rest and "latitude" not in info:
                        try:
                            info["latitude"] = float(rest.split("lat =", 1)[1].strip().split()[0])
                        except ValueError:
                            pass
                    cols.append((idx, short, unit))
                elif m := _CNV_NMEA_LL.match(s):
                    kind, deg, mins, hemi = m.group(1).lower(), int(m.group(2)), float(m.group(3)), m.group(4).upper()
                    val = deg + mins / 60.0
                    info[kind] = -val if hemi in ("S", "W") else val
                elif m := _CNV_HEADER_KV.match(s):
                    info[m.group(1).lower()] = m.group(2).strip()
                elif s.lower().startswith("# start_time"):
                    val = s.split("=", 1)[1].strip()
                    dt = _parse_cnv_start(val)
                    if dt:
                        info["start_time"] = dt.isoformat()
                        info["_start_ns"] = int(dt.timestamp() * 1e9)
                elif s.lower().startswith("# bad_flag"):
                    try:
                        bad_flag = float(s.split("=", 1)[1].strip())
                    except ValueError:
                        pass
                elif m := _CNV_INTERVAL.match(s):
                    info["interval"] = f"{m.group(1)}: {m.group(2)}"
                    if m.group(1).lower().startswith("sec"):
                        info["_dt_s"] = float(m.group(2))
                elif s.startswith("* Sea-Bird") and "instrument" not in info:
                    info["instrument"] = s.lstrip("* ").strip()
            else:
                if not s or s.startswith(("*", "#")):
                    continue
                vals = []
                for tok in s.split():
                    try:
                        v = float(tok)
                    except ValueError:
                        v = float("nan")
                    if math.isfinite(v) and bad_flag != 0 and abs(v - bad_flag) <= abs(bad_flag) * 1e-4:
                        v = float("nan")
                    vals.append(v)
                if len(vals) >= len(cols):
                    rows.append(vals[: len(cols)])
    info["bad_flag"] = bad_flag
    return info, cols, rows


def looks_like_cnv(head: bytes) -> bool:
    txt = head.decode("latin-1", "replace")
    lines = txt.splitlines()[:40]
    has_sbe = any("Sea-Bird" in ln or ln.startswith("# name 0 =") for ln in lines)
    return has_sbe and any(ln.startswith(("# name ", "* Sea-Bird")) for ln in lines)


def parse_cnv(path: str) -> Iterator[Channel]:
    """Sea-Bird .cnv CTD cast → depth/pressure, temp, conductivity, salinity, oxygen, sound velocity."""
    info, cols, rows = _read_cnv_header_and_rows(path)
    if not cols or not rows:
        raise ValueError("no Sea-Bird CTD columns or data rows found")
    arr = np.asarray(rows, dtype=np.float64)
    col_map = {short: i for i, short, _ in cols}
    start_ns = info.get("_start_ns", 0)

    if "timeS" in col_map:
        t_s = arr[:, col_map["timeS"]]
    elif "timeJ" in col_map:
        tj = arr[:, col_map["timeJ"]]
        ok_j = np.isfinite(tj)
        t_s = (tj - tj[ok_j][0]) * 86400.0 if ok_j.any() else tj
    elif "_dt_s" in info:
        t_s = np.arange(len(arr), dtype=np.float64) * float(info["_dt_s"])
    else:
        t_s = np.arange(len(arr), dtype=np.float64)
    ok_t = np.isfinite(t_s)
    if not ok_t.any():
        raise ValueError("no valid timestamps in Sea-Bird CNV file")
    arr = arr[ok_t]
    t_ns = start_ns + np.round(t_s[ok_t] * 1e9).astype(np.int64)

    seen_names: set[str] = set()
    has_depth = False
    press_arr: np.ndarray | None = None

    for idx, short, raw_unit in cols:
        if short in ("timeS", "timeJ", "scan", "flag"):
            continue
        v = arr[:, idx]
        ok = np.isfinite(v)
        if not ok.any():
            continue
        cname, unit = _CNV_CANONICAL.get(short, (f"cnv.{short}", raw_unit))
        if cname in seen_names:
            cname = f"{cname}_{idx}"
        seen_names.add(cname)
        if cname == "cnv.depth_m":
            has_depth = True
        if cname == "cnv.pressure_db":
            press_arr = v
        yield Channel(cname, unit, t_ns[ok], v[ok])

    if not has_depth and press_arr is not None:
        lat = float(info.get("latitude", 45.0))
        depth = _unesco_depth(press_arr, lat)
        ok = np.isfinite(depth)
        if ok.any():
            yield Channel("cnv.depth_m", "m", t_ns[ok], depth[ok])

    if "latitude" in info and "longitude" in info:
        yield Channel("cnv.lat", "deg", t_ns, np.full(len(t_ns), float(info["latitude"]), dtype=np.float64))
        yield Channel("cnv.lon", "deg", t_ns, np.full(len(t_ns), float(info["longitude"]), dtype=np.float64))


def cnv_metadata(path: str) -> dict:
    info, cols, rows = _read_cnv_header_and_rows(path)
    start_ns = info.pop("_start_ns", None)
    info.pop("_dt_s", None)
    clean_info = {k: str(v) for k, v in info.items() if not k.startswith("_")}
    clean_info["samples"] = str(len(rows))
    clean_info["sensors"] = ", ".join(s for _, s, _ in cols if s not in ("scan", "flag", "timeS", "timeJ"))
    meta: dict = {"info": clean_info, "events": []}
    if start_ns is not None:
        meta["utc_offset_ns"] = 0
    return meta


# ==================== Triton .xtf Sonar ====================

_XTF_HEADER_FMT = "<BB8s8s16sH64s64sHHHHBBHff12s10si12f"  # 256 bytes before ChanInfo[6]
_XTF_CHAN_DTYPE = {2: np.uint32, 3: np.uint16, 5: np.float32, 8: np.uint8}
_XTF_BPS_DTYPE = {1: np.uint8, 2: np.uint16, 4: np.uint32}


def looks_like_xtf(head: bytes) -> bool:
    if len(head) < 256 or head[0] != 0x7B or head[1] not in (1, 2):
        return False
    if len(head) >= 1026:
        return head[1024:1026] == b"\xce\xfa"
    return struct.unpack_from("<H", head, 166)[0] > 0


def _xtf_read_file_header(data: bytes) -> dict:
    if len(data) < 1024 or data[0] != 0x7B:
        raise ValueError("not a valid Triton XTF file (missing 0x7B header)")
    rec_prog = data[2:10].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    rec_ver = data[10:18].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    sonar_name = data[18:34].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    note = data[36:100].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    nav_units, n_sonar, n_bathy = struct.unpack_from("<HHH", data, 164)
    total_ch = n_sonar + n_bathy + data[170] + data[171] + struct.unpack_from("<H", data, 172)[0] + data[174]
    hdr_size = max(1024, ((max(total_ch, 1) + 5) // 6) * 1024)
    chans = []
    for i in range(max(6, total_ch)):
        off = 256 + i * 128
        if off + 128 > len(data) or off + 128 > hdr_size:
            break
        toc, sub, _, _, bps, res, name_b, _, freq = struct.unpack_from("<BBHHHI16sff", data, off)
        sf = data[off + 74]
        if toc != 0 or bps != 0:
            chans.append({
                "index": i,
                "type": toc,
                "sub": sub,
                "bps": bps or 1,
                "sample_format": sf,
                "name": name_b.split(b"\x00", 1)[0].decode("ascii", "replace").strip() or f"ch{i}",
                "frequency_khz": float(freq),
                "legacy_samples": res,
            })
    return {
        "recording_program": rec_prog,
        "version": rec_ver,
        "sonar_name": sonar_name,
        "note": note,
        "nav_units": nav_units,
        "n_sonar": n_sonar,
        "n_bathy": n_bathy,
        "header_size": hdr_size,
        "channels": chans,
    }


def _xtf_ping_time_ns(pkt: bytes, off: int, idx: int) -> tuple[int, bool]:
    yr, mo, dy, hr, mn, sc, hs = struct.unpack_from("<HBBBBBB", pkt, off + 14)
    if 1970 <= yr <= 2100 and 1 <= mo <= 12 and 1 <= dy <= 31 and hr < 24 and mn < 60 and sc < 60:
        dt = datetime(yr, mo, dy, hr, mn, sc, min(hs, 99) * 10000, tzinfo=UTC)
        return int(round(dt.timestamp() * 1e9)), True
    return idx * 100_000_000, False


def _xtf_iter_pings(data: bytes, hdr: dict):
    off = hdr["header_size"]
    sonar_chans = [c for c in hdr["channels"] if c["type"] in (1, 2, 3, 4)] or hdr["channels"]
    ping_idx = 0
    while off + 14 <= len(data):
        magic, hdr_type, _, nch = struct.unpack_from("<HBBH", data, off)
        if magic != 0xFACE:
            break
        nbytes = struct.unpack_from("<I", data, off + 10)[0]
        if nbytes < 14 or off + nbytes > len(data):
            break
        if hdr_type == 0 and nbytes >= 256:
            t_ns, utc_ok = _xtf_ping_time_ns(data, off, ping_idx)
            ping_num, sv = struct.unpack_from("<If", data, off + 36)
            water_temp = struct.unpack_from("<f", data, off + 64)[0]
            ship_spd, ship_gyro, ship_y, ship_x = struct.unpack_from("<ffdd", data, off + 120)
            sens_spd = struct.unpack_from("<f", data, off + 152)[0]
            sens_y, sens_x = struct.unpack_from("<dd", data, off + 160)
            sens_depth, sens_alt = struct.unpack_from("<ff", data, off + 192)
            pitch, roll, hdg, heave = struct.unpack_from("<ffff", data, off + 204)

            lat, lon = None, None
            for yy, xx in ((sens_y, sens_x), (ship_y, ship_x)):
                valid = math.isfinite(yy) and math.isfinite(xx) and (yy != 0 or xx != 0)
                if valid and abs(yy) <= 90 and abs(xx) <= 180:
                    lat, lon = yy, xx
                    break

            ch_data = []
            pos = off + 256
            for ci in range(nch):
                if pos + 64 > off + nbytes:
                    break
                ch_num, _, sr, gr, _, _, _, _, freq = struct.unpack_from("<HHfffffHH", data, pos)
                nsamp = struct.unpack_from("<I", data, pos + 42)[0]
                cinfo = sonar_chans[ci] if ci < len(sonar_chans) else (sonar_chans[0] if sonar_chans else {})
                if nsamp == 0:
                    nsamp = int(cinfo.get("legacy_samples", 0))
                sf = cinfo.get("sample_format", 0)
                bps = cinfo.get("bps", 1)
                dtype = _XTF_CHAN_DTYPE.get(sf) or _XTF_BPS_DTYPE.get(bps, np.uint8)
                itemsize = np.dtype(dtype).itemsize
                end = pos + 64 + nsamp * itemsize
                if end > off + nbytes:
                    break
                arr = np.frombuffer(data[pos + 64 : end], dtype=dtype).astype(np.float64)
                ch_data.append({
                    "channel": ch_num,
                    "slant_range_m": float(sr),
                    "ground_range_m": float(gr),
                    "frequency_khz": float(freq) if freq else float(cinfo.get("frequency_khz", 0.0)),
                    "samples": arr,
                })
                pos = end

            yield {
                "ping_idx": ping_idx,
                "ping_number": int(ping_num),
                "t_ns": t_ns,
                "utc_ok": utc_ok,
                "lat": lat,
                "lon": lon,
                "heading_deg": float(hdg) if hdg else float(ship_gyro),
                "speed": float(sens_spd) if sens_spd else float(ship_spd),
                "depth_m": float(sens_depth),
                "altitude_m": float(sens_alt),
                "pitch_deg": float(pitch),
                "roll_deg": float(roll),
                "heave_m": float(heave),
                "sound_velocity_m_s": float(sv),
                "water_temp_c": float(water_temp),
                "channels": ch_data,
            }
            ping_idx += 1
        off += nbytes


def parse_xtf(path: str) -> Iterator[Channel]:
    """Triton .xtf Sonar parser → ping navigation, attitude, depth, and backscatter peak/mean/RMS channels."""
    with open(path, "rb") as f:
        data = f.read()
    hdr = _xtf_read_file_header(data)
    pings = list(_xtf_iter_pings(data, hdr))
    if any(p["utc_ok"] for p in pings):
        pings = [p for p in pings if p["utc_ok"]]
    acc = _Acc()
    count = 0
    for p in pings:
        count += 1
        t = p["t_ns"]
        if p["lat"] is not None and p["lon"] is not None:
            acc.add("sonar.lat", "deg", t, p["lat"])
            acc.add("sonar.lon", "deg", t, p["lon"])
        acc.add("sonar.heading_deg", "deg", t, p["heading_deg"])
        acc.add("sonar.pitch_deg", "deg", t, p["pitch_deg"])
        acc.add("sonar.roll_deg", "deg", t, p["roll_deg"])
        acc.add("sonar.heave_m", "m", t, p["heave_m"])
        acc.add("sonar.sensor_depth_m", "m", t, p["depth_m"])
        acc.add("sonar.altitude_m", "m", t, p["altitude_m"])
        acc.add("sonar.speed", "m/s", t, p["speed"])
        if p["sound_velocity_m_s"] > 0:
            acc.add("sonar.sound_velocity_m_s", "m/s", t, p["sound_velocity_m_s"])
        if p["water_temp_c"] != 0:
            acc.add("sonar.water_temp_c", "°C", t, p["water_temp_c"])
        for c in p["channels"]:
            ch = c["channel"]
            arr = c["samples"]
            if len(arr):
                acc.add(f"sonar.ch{ch}.peak", "", t, float(arr.max()))
                acc.add(f"sonar.ch{ch}.mean", "", t, float(arr.mean()))
                acc.add(f"sonar.ch{ch}.rms", "", t, float(np.sqrt(np.mean(arr ** 2))))
            acc.add(f"sonar.ch{ch}.slant_range_m", "m", t, c["slant_range_m"])
            acc.add(f"sonar.ch{ch}.ground_range_m", "m", t, c["ground_range_m"])
            if c["frequency_khz"] > 0:
                acc.add(f"sonar.ch{ch}.frequency_khz", "kHz", t, c["frequency_khz"])
    if count == 0:
        raise ValueError("no sonar ping packets found in XTF file")
    return acc.channels()


def xtf_metadata(path: str) -> dict:
    with open(path, "rb") as f:
        data = f.read()
    hdr = _xtf_read_file_header(data)
    pings = list(_xtf_iter_pings(data, hdr))
    if any(p["utc_ok"] for p in pings):
        pings = [p for p in pings if p["utc_ok"]]
    freqs = sorted({round(c["frequency_khz"], 1) for c in hdr["channels"] if c["frequency_khz"] > 0})
    info = {
        "sonar": hdr["sonar_name"] or "Triton XTF",
        "recorder": f"{hdr['recording_program']} {hdr['version']}".strip(),
        "sonar_channels": str(hdr["n_sonar"]),
        "pings": str(len(pings)),
    }
    if freqs:
        info["frequency_khz"] = ", ".join(str(x) for x in freqs)
    if hdr["note"]:
        info["note"] = hdr["note"][:120]
    meta: dict = {"info": info, "events": []}
    if pings and pings[0]["utc_ok"]:
        meta["utc_offset_ns"] = 0
    return meta


def extract_sonar_waterfall(path: str, max_pings: int = 300, max_bins: int = 256,
                            channel: int | None = None) -> dict:
    """Downsampled 2D sonar backscatter waterfall matrix + per-ping nav for the Sonar Viewer."""
    with open(path, "rb") as f:
        data = f.read()
    hdr = _xtf_read_file_header(data)
    pings = list(_xtf_iter_pings(data, hdr))
    if any(p["utc_ok"] for p in pings):
        pings = [p for p in pings if p["utc_ok"]]
    if not pings:
        return {"channels": [], "selected_channel": None, "ping_count": 0, "pings": [], "matrix": [],
                "v_min": 0, "v_max": 0}

    avail = sorted({c["channel"] for p in pings for c in p["channels"]})
    sel = channel if channel in avail else (avail[0] if avail else None)
    if sel is None:
        return {"channels": [], "selected_channel": None, "ping_count": len(pings), "pings": [], "matrix": [],
                "v_min": 0, "v_max": 0}

    # Subsample pings uniformly to max_pings
    if len(pings) > max_pings:
        idx = np.linspace(0, len(pings) - 1, max_pings).astype(int)
        kept = [pings[i] for i in idx]
    else:
        kept = pings

    t0_ns = pings[0]["t_ns"]
    matrix: list[list[float]] = []
    nav: list[dict] = []
    vmin, vmax = None, None

    for p in kept:
        ch_entry = next((c for c in p["channels"] if c["channel"] == sel), None)
        if ch_entry is None or len(ch_entry["samples"]) == 0:
            continue
        arr = ch_entry["samples"]
        if len(arr) > max_bins:
            # Block-mean pooling into max_bins
            splits = np.array_split(arr, max_bins)
            binned = np.array([float(s.mean()) for s in splits], dtype=np.float64)
        else:
            binned = arr
        lo, hi = float(binned.min()), float(binned.max())
        vmin = lo if vmin is None else min(vmin, lo)
        vmax = hi if vmax is None else max(vmax, hi)
        matrix.append(np.round(binned, 2).tolist())
        nav.append({
            "ping": p["ping_number"],
            "t_s": round((p["t_ns"] - t0_ns) / 1e9, 3),
            "lat": p["lat"],
            "lon": p["lon"],
            "heading_deg": round(p["heading_deg"], 2),
            "depth_m": round(p["depth_m"], 2),
            "slant_range_m": round(ch_entry["slant_range_m"], 2),
        })

    ch_meta = []
    for ch_id in avail:
        info_c = next((c for c in hdr["channels"] if c["sub"] == ch_id or c["index"] == ch_id), None)
        ch_meta.append({
            "channel": ch_id,
            "name": info_c["name"] if info_c else f"Channel {ch_id}",
            "frequency_khz": info_c["frequency_khz"] if info_c else 0.0,
        })

    return {
        "channels": ch_meta,
        "selected_channel": sel,
        "ping_count": len(pings),
        "pings": nav,
        "matrix": matrix,
        "v_min": vmin or 0.0,
        "v_max": vmax or 0.0,
    }


# ==================== NMEA 2000 (canboat JSON & Actisense raw .n2k) ====================

_N2K_RAW_LINE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T-]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9a-fA-F,\s]+)$"
)
_N2K_ACTISENSE = re.compile(r"^A(\d+(?:\.\d+)?)\s+([0-9a-fA-F]{5})\s+([0-9a-fA-F]{5})\s+([0-9a-fA-F]+)$")
_N2K_FAST_PGNS = {129029}


def _n2k_ts_ns(raw_ts: str) -> int:
    s = raw_ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if len(s) > 10 and s[10] == "-":  # canboat format: 2011-04-25-10:16:41.791
        s = s[:10] + "T" + s[11:] + "+00:00"
    elif "+" not in s and "T" in s:
        s = s + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(round(dt.timestamp() * 1e9))


def _u16(b: bytes, off: int) -> int | None:
    v = struct.unpack_from("<H", b, off)[0]
    return None if v >= 0xFFFE else v


def _i16(b: bytes, off: int) -> int | None:
    v = struct.unpack_from("<h", b, off)[0]
    return None if v >= 0x7FFE else v


def _u32(b: bytes, off: int) -> int | None:
    v = struct.unpack_from("<I", b, off)[0]
    return None if v >= 0xFFFFFFFE else v


def _i32(b: bytes, off: int) -> int | None:
    v = struct.unpack_from("<i", b, off)[0]
    return None if v >= 0x7FFFFFFE else v


def _i64(b: bytes, off: int) -> int | None:
    v = struct.unpack_from("<q", b, off)[0]
    return None if v >= 0x7FFFFFFFFFFFFFFE else v


def _decode_n2k_pgn(pgn: int, b: bytes, acc: _Acc, t_ns: int) -> None:
    rad2deg = 180.0 / math.pi
    if pgn == 127250 and len(b) >= 8:
        if (h := _u16(b, 1)) is not None:
            deg = h * 1e-4 * rad2deg
            acc.add("N2K.heading_deg", "deg", t_ns, deg)
            ref = b[7] & 0x03
            if ref == 0:
                acc.add("N2K.heading_true_deg", "deg", t_ns, deg)
            elif ref == 1:
                acc.add("N2K.heading_mag_deg", "deg", t_ns, deg)
        if (dev := _i16(b, 3)) is not None:
            acc.add("N2K.deviation_deg", "deg", t_ns, dev * 1e-4 * rad2deg)
        if (var := _i16(b, 5)) is not None:
            acc.add("N2K.variation_deg", "deg", t_ns, var * 1e-4 * rad2deg)
    elif pgn == 127251 and len(b) >= 5:
        if (rot := _i32(b, 1)) is not None:
            acc.add("N2K.rate_of_turn_deg_s", "deg/s", t_ns, rot * 3.125e-8 * rad2deg)
    elif pgn == 127257 and len(b) >= 7:
        if (yaw := _i16(b, 1)) is not None:
            acc.add("N2K.yaw_deg", "deg", t_ns, yaw * 1e-4 * rad2deg)
        if (pitch := _i16(b, 3)) is not None:
            acc.add("N2K.pitch_deg", "deg", t_ns, pitch * 1e-4 * rad2deg)
        if (roll := _i16(b, 5)) is not None:
            acc.add("N2K.roll_deg", "deg", t_ns, roll * 1e-4 * rad2deg)
    elif pgn == 128259 and len(b) >= 5:
        if (ws := _u16(b, 1)) is not None:
            acc.add("N2K.water_speed_m_s", "m/s", t_ns, ws * 0.01)
        if (gs := _u16(b, 3)) is not None:
            acc.add("N2K.ground_speed_m_s", "m/s", t_ns, gs * 0.01)
    elif pgn == 128267 and len(b) >= 7:
        if (d := _u32(b, 1)) is not None:
            acc.add("N2K.depth_m", "m", t_ns, d * 0.01)
        if (off := _i16(b, 5)) is not None:
            acc.add("N2K.depth_offset_m", "m", t_ns, off * 0.001)
    elif pgn == 129025 and len(b) >= 8:
        if (lat := _i32(b, 0)) is not None and (lon := _i32(b, 4)) is not None:
            acc.add("GNSS.lat", "deg", t_ns, lat * 1e-7)
            acc.add("GNSS.lon", "deg", t_ns, lon * 1e-7)
    elif pgn == 129026 and len(b) >= 6:
        if (cog := _u16(b, 2)) is not None:
            acc.add("N2K.cog_deg", "deg", t_ns, cog * 1e-4 * rad2deg)
        if (sog := _u16(b, 4)) is not None:
            acc.add("N2K.sog_m_s", "m/s", t_ns, sog * 0.01)
    elif pgn == 129029 and len(b) >= 36:
        if (lat := _i64(b, 7)) is not None and (lon := _i64(b, 15)) is not None:
            acc.add("GNSS.lat", "deg", t_ns, lat * 1e-16)
            acc.add("GNSS.lon", "deg", t_ns, lon * 1e-16)
        if (alt := _i64(b, 23)) is not None:
            acc.add("GNSS.alt_m", "m", t_ns, alt * 1e-6)
        if b[33] < 0xFE:
            acc.add("GNSS.satellites", "", t_ns, float(b[33]))
        if (hdop := _i16(b, 34)) is not None:
            acc.add("GNSS.hdop", "", t_ns, hdop * 0.01)
    elif pgn == 130306 and len(b) >= 6:
        ws, wa, ref = _u16(b, 1), _u16(b, 3), b[5] & 0x07
        if ws is not None:
            acc.add("N2K.wind_speed_ms", "m/s", t_ns, ws * 0.01)
            if ref in (0, 3):
                acc.add("N2K.wind_speed_true_ms", "m/s", t_ns, ws * 0.01)
            elif ref == 2:
                acc.add("N2K.wind_speed_rel_ms", "m/s", t_ns, ws * 0.01)
        if wa is not None:
            acc.add("N2K.wind_angle_deg", "deg", t_ns, wa * 1e-4 * rad2deg)
    elif pgn == 130310 and len(b) >= 7:
        if (wt := _u16(b, 1)) is not None:
            acc.add("N2K.water_temp_c", "°C", t_ns, wt * 0.01 - 273.15)
        if (at := _u16(b, 3)) is not None:
            acc.add("N2K.air_temp_c", "°C", t_ns, at * 0.01 - 273.15)
        if (pr := _u16(b, 5)) is not None:
            acc.add("N2K.pressure_hpa", "hPa", t_ns, float(pr))
    elif pgn == 130311 and len(b) >= 8:
        temp_src = b[1] & 0x3F
        if (tp := _u16(b, 2)) is not None:
            val_c = tp * 0.01 - 273.15
            acc.add("N2K.temp_c", "°C", t_ns, val_c)
            if temp_src == 0:
                acc.add("N2K.water_temp_c", "°C", t_ns, val_c)
            elif temp_src == 1:
                acc.add("N2K.air_temp_c", "°C", t_ns, val_c)
        if (hum := _i16(b, 4)) is not None:
            acc.add("N2K.humidity_pct", "%", t_ns, hum * 0.004)
        if (pr := _u16(b, 6)) is not None:
            acc.add("N2K.pressure_hpa", "hPa", t_ns, float(pr))


_JSON_FIELD_MAP: dict[int, dict[str, tuple[str, str]]] = {
    127250: {"Heading": ("N2K.heading_deg", "deg"), "Deviation": ("N2K.deviation_deg", "deg"),
             "Variation": ("N2K.variation_deg", "deg")},
    127251: {"Rate": ("N2K.rate_of_turn_deg_s", "deg/s")},
    127257: {"Yaw": ("N2K.yaw_deg", "deg"), "Pitch": ("N2K.pitch_deg", "deg"), "Roll": ("N2K.roll_deg", "deg")},
    128259: {"Speed Water Referenced": ("N2K.water_speed_m_s", "m/s"),
             "Speed Ground Referenced": ("N2K.ground_speed_m_s", "m/s")},
    128267: {"Depth": ("N2K.depth_m", "m"), "Offset": ("N2K.depth_offset_m", "m")},
    129025: {"Latitude": ("GNSS.lat", "deg"), "Longitude": ("GNSS.lon", "deg")},
    129026: {"COG": ("N2K.cog_deg", "deg"), "SOG": ("N2K.sog_m_s", "m/s")},
    129029: {"Latitude": ("GNSS.lat", "deg"), "Longitude": ("GNSS.lon", "deg"), "Altitude": ("GNSS.alt_m", "m"),
             "Number of SVs": ("GNSS.satellites", ""), "HDOP": ("GNSS.hdop", "")},
    130306: {"Wind Speed": ("N2K.wind_speed_ms", "m/s"), "Wind Angle": ("N2K.wind_angle_deg", "deg")},
    130310: {"Water Temperature": ("N2K.water_temp_c", "°C"),
             "Outside Ambient Air Temperature": ("N2K.air_temp_c", "°C"),
             "Atmospheric Pressure": ("N2K.pressure_hpa", "hPa")},
    130311: {"Temperature": ("N2K.temp_c", "°C"), "Humidity": ("N2K.humidity_pct", "%"),
             "Atmospheric Pressure": ("N2K.pressure_hpa", "hPa")},
    127489: {"Oil pressure": ("N2K.oil_pressure_kpa", "kPa"), "Temperature": ("N2K.engine_temp_c", "°C"),
             "Alternator Potential": ("N2K.alternator_v", "V"), "Fuel Rate": ("N2K.fuel_rate_l_h", "L/h"),
             "Engine Load": ("N2K.engine_load_pct", "%")},
}


def looks_like_n2k(head: bytes) -> bool:
    txt = head.decode("utf-8", "replace")
    for line in txt.splitlines()[:30]:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if _N2K_RAW_LINE.match(s) or _N2K_ACTISENSE.match(s):
            return True
        if s.startswith("{") and '"pgn"' in s and '"fields"' in s:
            return True
        if s.startswith("[") and '"pgn"' in txt:
            return True
        return False
    return False


def _decode_n2k_json_obj(obj: dict, acc: _Acc, counts: dict[int, int]) -> bool:
    pgn = obj.get("pgn")
    ts = obj.get("timestamp")
    fields = obj.get("fields")
    if not isinstance(pgn, int) or not isinstance(fields, dict) or not ts:
        return False
    t_ns = _n2k_ts_ns(str(ts))
    if t_ns < 86_400_000_000_000:  # skip 1970-01-01 dummy test timestamps if mixed with real years
        pass
    counts[pgn] = counts.get(pgn, 0) + 1
    fmap = _JSON_FIELD_MAP.get(pgn)
    if fmap:
        for k, (ch, unit) in fmap.items():
            if k in fields and isinstance(fields[k], int | float) and not isinstance(fields[k], bool):
                acc.add(ch, unit, t_ns, float(fields[k]))
    else:
        for k, v in fields.items():
            if isinstance(v, int | float) and not isinstance(v, bool):
                safe = re.sub(r"[^A-Za-z0-9_]+", "_", k).strip("_").lower()
                acc.add(f"N2K.pgn{pgn}.{safe}", "", t_ns, float(v))
    return True


def _parse_n2k_internal(path: str) -> tuple[_Acc, dict[int, int], bool]:
    acc = _Acc()
    counts: dict[int, int] = {}
    fast_buf: dict[tuple[int, int, int], bytearray] = {}
    fast_len: dict[tuple[int, int, int], int] = {}
    utc_known = False

    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()

    stripped = text.lstrip()
    if stripped.startswith("["):
        arr = json.loads(stripped)
        for obj in arr:
            if isinstance(obj, dict) and _decode_n2k_json_obj(obj, acc, counts):
                utc_known = True
        return acc, counts, utc_known

    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("{"):
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and _decode_n2k_json_obj(obj, acc, counts):
                utc_known = True
            continue
        if m := _N2K_RAW_LINE.match(s):
            t_ns = _n2k_ts_ns(m.group(1))
            utc_known = True
            pgn, src, length = int(m.group(3)), int(m.group(4)), int(m.group(6))
            raw = bytes(int(h.strip(), 16) for h in m.group(7).split(",") if h.strip())
            counts[pgn] = counts.get(pgn, 0) + 1
            if pgn in _N2K_FAST_PGNS and length == 8 and len(raw) == 8:
                seq, frame_idx = (raw[0] >> 5) & 0x07, raw[0] & 0x1F
                key = (pgn, src, seq)
                if frame_idx == 0:
                    fast_len[key] = raw[1]
                    fast_buf[key] = bytearray(raw[2:])
                elif key in fast_buf:
                    fast_buf[key].extend(raw[1:])
                    if len(fast_buf[key]) >= fast_len[key]:
                        payload = bytes(fast_buf.pop(key)[: fast_len.pop(key)])
                        _decode_n2k_pgn(pgn, payload, acc, t_ns)
            else:
                _decode_n2k_pgn(pgn, raw[:length] if length <= len(raw) else raw, acc, t_ns)
        elif m := _N2K_ACTISENSE.match(s):
            t_ns = round(float(m.group(1)) * 1e9)
            can_id = int(m.group(3), 16)
            pgn = (can_id >> 8) & 0x3FFFF
            if ((pgn >> 8) & 0xFF) < 240:
                pgn &= 0x3FF00
            raw = bytes.fromhex(m.group(4))
            counts[pgn] = counts.get(pgn, 0) + 1
            _decode_n2k_pgn(pgn, raw, acc, t_ns)

    return acc, counts, utc_known


def parse_n2k(path: str) -> Iterator[Channel]:
    """NMEA 2000 (canboat JSON / Actisense raw .n2k text) → decoded PGN engineering channels."""
    acc, counts, _ = _parse_n2k_internal(path)
    if not acc.data:
        raise ValueError(f"no decodable NMEA 2000 PGNs found (saw {len(counts)} PGN types)")
    for ch in acc.channels():
        if len(ch.t_ns) > 1 and np.any(np.diff(ch.t_ns) < 0):
            order = np.argsort(ch.t_ns, kind="stable")
            yield Channel(ch.name, ch.unit, ch.t_ns[order], ch.v[order])
        else:
            yield ch


def n2k_metadata(path: str) -> dict:
    _, counts, utc_known = _parse_n2k_internal(path)
    meta: dict = {
        "n2k": {"pgns": {str(k): v for k, v in sorted(counts.items())}, "messages": sum(counts.values())},
        "info": {"pgn_types": str(len(counts)), "messages": str(sum(counts.values()))},
        "events": [],
    }
    if utc_known:
        meta["utc_offset_ns"] = 0
    return meta
