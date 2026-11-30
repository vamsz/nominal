"""GoPro GPMF telemetry from an MP4 (stdlib only): finds the 'gpmd' metadata track through the MP4 sample tables,
then decodes each payload's KLV streams (GPS5, ACCL, GYRO, ...). Spec: github.com/gopro/gpmf-parser (Apache-2.0).

Sample timing follows gpmf-parser: the N values in one payload are spread evenly over that payload's MP4 duration."""

import struct
from datetime import UTC, datetime

# GPMF type char → struct code (big-endian)
TYPES = {"b": "b", "B": "B", "s": "h", "S": "H", "l": "i", "L": "I", "f": "f", "d": "d", "j": "q", "J": "Q"}
# streams turned into channels: key → (channel base name, labels per element)
STREAMS = {
    "GPS5": ("gps", ["lat_deg", "lon_deg", "alt_m", "speed_2d_ms", "speed_3d_ms"]),
    "GPS9": ("gps", ["lat_deg", "lon_deg", "alt_m", "speed_2d_ms", "speed_3d_ms", "days", "secs", "dop", "fix"]),
    "ACCL": ("accl", ["z_ms2", "x_ms2", "y_ms2"]),   # GoPro camera axes order Z, X, Y (gpmf-parser docs)
    "GYRO": ("gyro", ["z_rads", "x_rads", "y_rads"]),
    "MAGN": ("magn", ["z_ut", "x_ut", "y_ut"]),
    "GRAV": ("grav", ["x", "y", "z"]),
    "CORI": ("cori", ["w", "x", "y", "z"]),
    "IORI": ("iori", ["w", "x", "y", "z"]),
    "ISOE": ("camera", ["iso"]),
    "SHUT": ("camera", ["shutter_s"]),
}
UNITS = {"lat_deg": "deg", "lon_deg": "deg", "alt_m": "m", "speed_2d_ms": "m/s", "speed_3d_ms": "m/s", "z_ms2": "m/s²",
         "x_ms2": "m/s²", "y_ms2": "m/s²", "z_rads": "rad/s", "x_rads": "rad/s", "y_rads": "rad/s", "shutter_s": "s",
         "z_ut": "µT", "x_ut": "µT", "y_ut": "µT"}


def _boxes(f, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        hdr = 8
        if size == 1:
            size, hdr = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield kind.decode("latin-1"), pos + hdr, pos + size
        pos += size


def _child(f, start, end, kind):
    return next(((a, b) for k, a, b in _boxes(f, start, end) if k == kind), None)


def _gpmd_samples(f, size: int):
    """[(offset, size, t_start_s, duration_s)] of the GPMF track, plus the movie duration (s)."""
    moov = _child(f, 0, size, "moov")
    if not moov:
        raise ValueError("not an MP4 (no moov box)")
    movie_s = None
    mvhd = _child(f, *moov, "mvhd")
    if mvhd:
        f.seek(mvhd[0])
        ver = f.read(1)[0]
        f.seek(mvhd[0] + (20 if ver == 1 else 12))
        ts = struct.unpack(">I", f.read(4))[0]
        dur = struct.unpack(">Q" if ver == 1 else ">I", f.read(8 if ver == 1 else 4))[0]
        movie_s = dur / ts if ts else None
    for kind, a, b in _boxes(f, *moov):
        if kind != "trak":
            continue
        mdia = _child(f, a, b, "mdia")
        minf = mdia and _child(f, *mdia, "minf")
        stbl = minf and _child(f, *minf, "stbl")
        stsd = stbl and _child(f, *stbl, "stsd")
        if not stsd:
            continue
        f.seek(stsd[0] + 12)
        if f.read(4) != b"gpmd":
            continue
        mdhd = _child(f, *mdia, "mdhd")
        f.seek(mdhd[0])
        ver = f.read(1)[0]
        f.seek(mdhd[0] + (20 if ver == 1 else 12))
        timescale = struct.unpack(">I", f.read(4))[0]

        def table(name, stbl=stbl):
            box = _child(f, *stbl, name)
            if not box:
                return None
            f.seek(box[0] + 4)
            return box, struct.unpack(">I", f.read(4))[0]

        (stsz, _), (stts, n_stts) = table("stsz"), table("stts")
        f.seek(stsz[0] + 4)
        fixed, count = struct.unpack(">II", f.read(8))
        sizes = [fixed] * count if fixed else list(struct.unpack(f">{count}I", f.read(4 * count)))
        co, wide = table("stco"), False
        if not co:
            co, wide = table("co64"), True
        cbox, n_chunks = co
        f.seek(cbox[0] + 8)
        offs = list(struct.unpack(f">{n_chunks}{'Q' if wide else 'I'}", f.read((8 if wide else 4) * n_chunks)))
        stsc, n_stsc = table("stsc")
        f.seek(stsc[0] + 8)
        stsc_rows = [struct.unpack(">III", f.read(12)) for _ in range(n_stsc)]
        f.seek(stts[0] + 8)
        durs = []
        for _ in range(n_stts):
            n, d = struct.unpack(">II", f.read(8))
            durs += [d] * n
        # chunk → samples (stsc), samples within a chunk are contiguous
        out, s_i, t = [], 0, 0
        for ci, off in enumerate(offs):
            per = next(r[1] for r in reversed(stsc_rows) if r[0] <= ci + 1)
            for _ in range(per):
                if s_i >= count:
                    break
                d = durs[s_i] if s_i < len(durs) else (durs[-1] if durs else 0)
                out.append((off, sizes[s_i], t / timescale, d / timescale))
                off += sizes[s_i]
                t += d
                s_i += 1
        return out, movie_s
    raise ValueError("no GoPro GPMF telemetry track (gpmd) in this MP4")


def _klv(buf: bytes, pos: int, end: int):
    while pos + 8 <= end:
        key = buf[pos:pos + 4].decode("latin-1")
        typ, ssize, rep = chr(buf[pos + 4]), buf[pos + 5], struct.unpack(">H", buf[pos + 6:pos + 8])[0]
        n = ssize * rep
        yield key, typ, ssize, rep, pos + 8
        pos += 8 + ((n + 3) & ~3)


def _values(buf, typ, ssize, rep, at):
    code = TYPES.get(typ)
    if not code:
        return None
    w = struct.calcsize(code)
    per = ssize // w
    flat = struct.unpack(f">{per * rep}{code}", buf[at:at + per * rep * w])
    return [flat[i * per:(i + 1) * per] for i in range(rep)]


def parse(path: str) -> dict:
    """{"channels": {name: (t_s, v, unit)}, "utc_start": datetime|None, "duration_s": float|None, "device": str}"""
    import os
    size = os.path.getsize(path)
    chans: dict[str, tuple[list, list, str]] = {}
    utc0, device = None, ""
    with open(path, "rb") as f:
        samples, movie_s = _gpmd_samples(f, size)
        for off, n, t0, dur in samples:
            f.seek(off)
            buf = f.read(n)
            for key, _t, _s, _r, at in _klv(buf, 0, len(buf)):
                if key != "DEVC":
                    continue
                dend = at + _s * _r
                for k2, _t2, s2, r2, a2 in _klv(buf, at, dend):
                    if k2 == "DVNM" and not device:
                        device = buf[a2:a2 + s2 * r2].rstrip(b"\0").decode("latin-1", "replace")
                    if k2 != "STRM":
                        continue
                    scal, data, fix = None, [], 3
                    for k3, t3, s3, r3, a3 in _klv(buf, a2, a2 + s2 * r2):
                        if k3 == "SCAL":
                            rows3 = _values(buf, t3, s3, r3, a3) or []
                            scal = [x for row in rows3 for x in row] or None  # one divisor, or one per element
                        elif k3 == "GPSU" and utc0 is None and t3 == "U":
                            s = buf[a3:a3 + 16].decode("latin-1")  # yymmddhhmmss.sss
                            try:
                                utc0 = datetime.strptime(s[:12], "%y%m%d%H%M%S").replace(
                                    microsecond=int(float("0" + s[12:]) * 1e6), tzinfo=UTC)
                                utc0 = (utc0, t0)
                            except ValueError:
                                pass
                        elif k3 == "GPSF":  # 0 = no fix: the receiver's lat/lon/alt are not real positions
                            fix = (_values(buf, t3, s3, r3, a3) or [[3]])[0][0]
                        elif k3 in STREAMS:
                            data.append((k3, _values(buf, t3, s3, r3, a3)))
                    for k3, rows in data:
                        if not rows or (k3.startswith("GPS") and fix < 2):
                            continue
                        base, labels = STREAMS[k3]
                        for j, label in enumerate(labels[:len(rows[0])]):
                            sc = (scal[j] if scal and j < len(scal) else scal[0]) if scal else 1
                            name = f"{base}.{label}"
                            ts, vs, _u = chans.setdefault(name, ([], [], UNITS.get(label, "")))
                            for i, row in enumerate(rows):
                                ts.append(t0 + dur * i / len(rows))
                                vs.append(row[j] / (sc or 1))
    start = None
    if utc0:  # GPSU is the UTC time of its payload: the file starts that payload-offset earlier
        from datetime import timedelta
        start = utc0[0] - timedelta(seconds=utc0[1])
    return {"channels": chans, "utc_start": start, "duration_s": movie_s, "device": device}


def looks_like_mp4(head: bytes) -> bool:
    return len(head) >= 12 and head[4:8] == b"ftyp"


if __name__ == "__main__":  # quick look at a real file: python -m app.gpmf ../testdata/real/karma_drone.mp4
    import sys
    r = parse(sys.argv[1])
    print(r["device"], r["utc_start"], r["duration_s"])
    for k, (t, v, u) in r["channels"].items():
        print(f"{k:22s} {u:6s} n={len(v):5d} t={t[0]:.2f}..{t[-1]:.2f} v={min(v):.5g}..{max(v):.5g}")
