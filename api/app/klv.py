"""STANAG 4609 motion imagery: MPEG-2 transport stream → MISB ST 0601 UAS Datalink Local Set (stdlib).

The TS is demuxed by its PAT/PMT; the metadata elementary stream (stream type 0x06 private data or 0x15 metadata)
carries KLV packets keyed by the 0601 universal key. Each local set has its own UNIX time stamp (tag 2, µs UTC), so
platform position / attitude, sensor pointing and the frame footprint land on the same clock as the video."""

from collections.abc import Iterator

UAS_LS_KEY = bytes.fromhex("060E2B34020B01010E01030101000000")
TS = 188


def _ber(buf: bytes, i: int) -> tuple[int, int]:
    n = buf[i]
    if n < 0x80:
        return n, i + 1
    k = n & 0x7F
    return int.from_bytes(buf[i + 1 : i + 1 + k], "big"), i + 1 + k


def _scaled(raw: bytes, lo: float, hi: float, signed: bool) -> float | None:
    n = len(raw)
    v = int.from_bytes(raw, "big", signed=signed)
    if signed and v == -(1 << (8 * n - 1)):  # reserved "error" value
        return None
    span = (1 << (8 * n)) - (2 if signed else 1)
    return v * (hi - lo) / span + (0 if signed else lo)


# ST 0601 tags → (channel name, unit, lo, hi, signed); integer-mapped per the standard's formulas
TAGS = {
    5: ("platform.heading", "deg", 0, 360, False),
    6: ("platform.pitch", "deg", -20, 20, True),
    7: ("platform.roll", "deg", -50, 50, True),
    8: ("platform.true_airspeed", "m/s", 0, 255, False),
    9: ("platform.indicated_airspeed", "m/s", 0, 255, False),
    13: ("sensor.lat", "deg", -90, 90, True),
    14: ("sensor.lon", "deg", -180, 180, True),
    15: ("sensor.alt", "m", -900, 19000, False),
    16: ("sensor.hfov", "deg", 0, 180, False),
    17: ("sensor.vfov", "deg", 0, 180, False),
    18: ("sensor.rel_azimuth", "deg", 0, 360, False),
    19: ("sensor.rel_elevation", "deg", -180, 180, True),
    20: ("sensor.rel_roll", "deg", 0, 360, False),
    21: ("sensor.slant_range", "m", 0, 5_000_000, False),
    22: ("target.width", "m", 0, 10_000, False),
    23: ("frame_center.lat", "deg", -90, 90, True),
    24: ("frame_center.lon", "deg", -180, 180, True),
    25: ("frame_center.alt", "m", -900, 19000, False),
    **{
        t: (f"corner{(t - 26) // 2 + 1}.{'dlat' if t % 2 == 0 else 'dlon'}", "deg", -0.075, 0.075, True)
        for t in range(26, 34)
    },
    40: ("target.lat", "deg", -90, 90, True),
    41: ("target.lon", "deg", -180, 180, True),
    56: ("platform.ground_speed", "m/s", 0, 255, False),
}
# byte length each tag must have (ST 0601); a deployed encoder that differs (e.g. tag 22 in 4 bytes) is reported,
# not mis-scaled
LENGTH = {
    5: 2,
    6: 2,
    7: 2,
    8: 1,
    9: 1,
    13: 4,
    14: 4,
    15: 2,
    16: 2,
    17: 2,
    18: 4,
    19: 4,
    20: 4,
    21: 4,
    22: 2,
    23: 4,
    24: 4,
    25: 2,
    **{t: 2 for t in range(26, 34)},
    40: 4,
    41: 4,
    56: 1,
}
TEXT = {
    3: "mission_id",
    4: "platform_tail_number",
    10: "platform_designation",
    11: "image_source_sensor",
    12: "image_coordinate_system",
}


def local_set(body: bytes) -> dict:
    """One 0601 local set → {"t_us": int|None, "values": {name: (value, unit)}, "text": {...}, "checksum_ok": bool}."""
    out: dict = {"t_us": None, "values": {}, "text": {}, "checksum_ok": True, "issues": []}
    i = 0
    while i < len(body):
        tag = body[i]
        if tag & 0x80:  # BER-OID tags beyond 127: skip (none of the ones we map)
            while i < len(body) and body[i] & 0x80:
                i += 1
        i += 1
        if i >= len(body):
            break
        n, i = _ber(body, i)
        raw = body[i : i + n]
        i += n
        if tag == 2 and n == 8:
            out["t_us"] = int.from_bytes(raw, "big")
        elif tag in TAGS and n != LENGTH.get(tag, n):
            out["issues"].append(f"tag {tag} ({TAGS[tag][0]}) is {n} bytes, ST 0601 says {LENGTH[tag]}: not decoded")
        elif tag in TAGS and n:
            name, unit, lo, hi, signed = TAGS[tag]
            v = _scaled(raw, lo, hi, signed)
            if v is not None:
                out["values"][name] = (v, unit)
        elif tag in TEXT:
            out["text"][TEXT[tag]] = raw.decode("latin-1", "replace").strip("\0 ")
    return out


def _checksum(packet: bytes) -> bool:
    """Tag 1 (last item): 16-bit running sum over the whole packet up to the checksum value."""
    if len(packet) < 4 or packet[-4] != 1 or packet[-3] != 2:
        return True  # no checksum present
    s = 0
    for k, b in enumerate(packet[:-2]):
        s += b << (8 * ((k + 1) % 2))
    return (s & 0xFFFF) == int.from_bytes(packet[-2:], "big")


def _pes_payloads(path: str) -> Iterator[bytes]:
    """PES payloads of the KLV metadata stream(s), from PAT → PMT stream types 0x06 / 0x15."""
    klv_pids: set[int] = set()
    pmt_pids: set[int] = set()
    bufs: dict[int, bytearray] = {}
    with open(path, "rb") as f:
        while (p := f.read(TS)) and len(p) == TS:
            if p[0] != 0x47:
                continue
            pid = ((p[1] & 0x1F) << 8) | p[2]
            start = bool(p[1] & 0x40)
            af = (p[3] >> 4) & 3
            o = 4 + (1 + p[4] if af in (2, 3) else 0)
            if af == 2 or o >= TS:
                continue
            pay = p[o:]
            if pid == 0 and start:
                sec = pay[1 + pay[0] :]
                ln = ((sec[1] & 0x0F) << 8) | sec[2]
                prog = sec[8 : 3 + ln - 4]
                pmt_pids |= {
                    ((prog[k + 2] & 0x1F) << 8) | prog[k + 3]
                    for k in range(0, len(prog) - 3, 4)
                    if (prog[k] << 8 | prog[k + 1]) != 0
                }
            elif pid in pmt_pids and start:
                sec = pay[1 + pay[0] :]
                ln = ((sec[1] & 0x0F) << 8) | sec[2]
                k = 12 + (((sec[10] & 0x0F) << 8) | sec[11])
                while k + 5 <= 3 + ln - 4:
                    st, ep = sec[k], ((sec[k + 1] & 0x1F) << 8) | sec[k + 2]
                    if st in (0x06, 0x15):
                        klv_pids.add(ep)
                    k += 5 + (((sec[k + 3] & 0x0F) << 8) | sec[k + 4])
            elif pid in klv_pids:
                if start:
                    if pid in bufs and len(bufs[pid]) > 9:
                        b = bufs[pid]
                        yield bytes(b[9 + b[8] :])  # strip the PES header
                    bufs[pid] = bytearray(pay)
                elif pid in bufs:
                    bufs[pid] += pay
    for b in bufs.values():
        if len(b) > 9:
            yield bytes(b[9 + b[8] :])


def packets(path: str) -> Iterator[dict]:
    """Every 0601 local set in the stream (checksum-verified), in stream order."""
    for payload in _pes_payloads(path):
        i = 0
        while (j := payload.find(UAS_LS_KEY, i)) >= 0:
            n, s = _ber(payload, j + 16)
            body = payload[s : s + n]
            if len(body) < n:
                break
            ls = local_set(body)
            ls["checksum_ok"] = _checksum(payload[j : s + n])
            yield ls
            i = s + n


def looks_like_ts(head: bytes) -> bool:
    return len(head) >= 3 * TS and all(head[k * TS] == 0x47 for k in range(3))


def stream_types(path: str) -> list[int]:
    """Elementary stream types from the PMT (0x1B H.264 plays in browsers; 0x02 MPEG-2 needs transcoding)."""
    with open(path, "rb") as f:
        data = f.read(TS * 2000)
    pmt: set[int] = set()
    for off in range(0, len(data) - TS + 1, TS):
        p = data[off : off + TS]
        if p[0] != 0x47 or not p[1] & 0x40:
            continue
        pid = ((p[1] & 0x1F) << 8) | p[2]
        af = (p[3] >> 4) & 3
        pay = p[4 + (1 + p[4] if af in (2, 3) else 0) :]
        sec = pay[1 + pay[0] :]
        if pid == 0:
            ln = ((sec[1] & 0x0F) << 8) | sec[2]
            prog = sec[8 : 3 + ln - 4]
            pmt |= {((prog[k + 2] & 0x1F) << 8) | prog[k + 3] for k in range(0, len(prog) - 3, 4)}
        elif pid in pmt:
            ln = ((sec[1] & 0x0F) << 8) | sec[2]
            k, out = 12 + (((sec[10] & 0x0F) << 8) | sec[11]), []
            while k + 5 <= 3 + ln - 4:
                out.append(sec[k])
                k += 5 + (((sec[k + 3] & 0x0F) << 8) | sec[k + 4])
            return out
    return []


def _pts(pes: bytes) -> int | None:
    if len(pes) < 14 or pes[:3] != b"\x00\x00\x01" or not pes[7] & 0x80:
        return None
    b = pes[9:14]
    return ((b[0] >> 1) & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1


def video_offset(path: str) -> float | None:
    """Seconds from the first video frame to the first KLV local set, on the stream's 90 kHz clock. Synchronous KLV
    carries its own PTS; asynchronous KLV belongs to the video frame multiplexed next to it (its PTS), since encoders
    run PTS well ahead of the PCR (10 s on the real Day Flight stream)."""
    video_pids: set[int] = set()
    klv_pids: set[int] = set()
    pmt: set[int] = set()
    v0 = vlast = None
    with open(path, "rb") as f:
        while (p := f.read(TS)) and len(p) == TS:
            if p[0] != 0x47:
                continue
            pid = ((p[1] & 0x1F) << 8) | p[2]
            start, af = bool(p[1] & 0x40), (p[3] >> 4) & 3
            o = 4 + (1 + p[4] if af in (2, 3) else 0)
            if af == 2 or o >= TS:
                continue
            pay = p[o:]
            if pid == 0 and start:
                sec = pay[1 + pay[0] :]
                ln = ((sec[1] & 0x0F) << 8) | sec[2]
                prog = sec[8 : 3 + ln - 4]
                pmt |= {
                    ((prog[k + 2] & 0x1F) << 8) | prog[k + 3]
                    for k in range(0, len(prog) - 3, 4)
                    if (prog[k] << 8 | prog[k + 1]) != 0
                }
            elif pid in pmt and start:
                sec = pay[1 + pay[0] :]
                ln = ((sec[1] & 0x0F) << 8) | sec[2]
                k = 12 + (((sec[10] & 0x0F) << 8) | sec[11])
                while k + 5 <= 3 + ln - 4:
                    st, ep = sec[k], ((sec[k + 1] & 0x1F) << 8) | sec[k + 2]
                    (video_pids if st in (0x1B, 0x24, 0x02) else klv_pids if st in (0x06, 0x15) else set()).add(ep)
                    k += 5 + (((sec[k + 3] & 0x0F) << 8) | sec[k + 4])
            elif pid in video_pids and start:
                if (t := _pts(pay)) is not None:
                    vlast = t / 90000
                    v0 = vlast if v0 is None else v0
            elif pid in klv_pids and start and UAS_LS_KEY in pay and v0 is not None:
                t = _pts(pay)
                return (t / 90000 if t is not None else vlast) - v0
    return None
