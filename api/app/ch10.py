"""IRIG 106 Chapter 10 recorder files (stdlib): TMATS, time, MIL-STD-1553 (format 1) and ARINC 429 (format 0).

Packet header (24 bytes, little-endian): sync 0xEB25, channel id, packet length, data length, data type version,
sequence, flags, data type, 48-bit relative time counter (RTC, 10 MHz), header checksum. Time F1 packets tie an RTC
value to IRIG time, so every 1553 message (own intra-packet RTC stamp) and 429 word (gap times from the packet RTC)
gets an absolute time. Field layouts per IRIG 106 Ch10 (cross-checked with atac/pychapter10)."""

import re
import struct
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

SYNC = 0xEB25
TMATS, TIME_F1, MS1553_F1, ARINC429_F0 = 0x01, 0x11, 0x19, 0x38


def packets(path: str) -> Iterator[tuple[int, int, int, int, bytes]]:
    """(channel_id, data_type, flags, rtc, body) per packet; stops at the first broken header (truncated file)."""
    with open(path, "rb") as f:
        while True:
            h = f.read(24)
            if len(h) < 24:
                return
            sync, ch, plen, dlen, _ver, _seq, flags, dt = struct.unpack_from("<HHIIBBBB", h)
            if sync != SYNC or plen < 24 or dlen > plen:
                return
            rtc = int.from_bytes(h[16:22], "little")
            sec = 12 if flags & 0x80 else 0  # secondary header present
            rest = f.read(plen - 24)
            if len(rest) < plen - 24:
                return
            yield ch, dt, flags, rtc, rest[sec:sec + dlen]


def tmats(path: str) -> str:
    for _ch, dt, _f, _rtc, body in packets(path):
        if dt == TMATS:
            return body[4:].decode("latin-1", "replace")
    return ""


def year_hint(tmats_text: str) -> int | None:
    """Time F1 in IRIG day format has no year: take it from TMATS dates (G\\OD, R-x\\RI4, "on YYYY/..")."""
    for pat in (r"G\\OD:(\d\d)-(\d\d)-(\d{4})", r"RI4:\d\d-\d\d-(\d{4})", r"(?:on|date)\s+(\d{4})[/-]\d\d[/-]\d\d"):
        if m := re.search(pat, tmats_text, re.I):
            return int(m.groups()[-1])
    return None


def _bcd_time(body: bytes, year: int | None) -> datetime | None:
    """Time F1 payload (after the 4-byte channel-specific word) → UTC datetime."""
    csdw = int.from_bytes(body[:4], "little")
    date_fmt = (csdw >> 9) & 1
    w = struct.unpack_from("<HHH", body, 4) if len(body) >= 10 else None
    if w is None:
        return None
    ms = ((w[0] >> 4) & 0xF) * 100 + (w[0] & 0xF) * 10
    s = ((w[0] >> 12) & 0x7) * 10 + ((w[0] >> 8) & 0xF)
    mi = ((w[1] >> 4) & 0x7) * 10 + (w[1] & 0xF)
    hr = ((w[1] >> 12) & 0x3) * 10 + ((w[1] >> 8) & 0xF)
    if date_fmt == 0:  # IRIG day of year
        doy = ((w[2] >> 8) & 0x3) * 100 + ((w[2] >> 4) & 0xF) * 10 + (w[2] & 0xF)
        if year is None or not 1 <= doy <= 366:
            return None
        base = datetime(year, 1, 1, tzinfo=UTC) + timedelta(days=doy - 1)
    else:  # day / month / year
        w3 = struct.unpack_from("<H", body, 10)[0]
        day = ((w[2] >> 4) & 0x3) * 10 + (w[2] & 0xF)
        mon = ((w[2] >> 12) & 0x1) * 10 + ((w[2] >> 8) & 0xF)
        yr = ((w3 >> 12) & 0x3) * 1000 + ((w3 >> 8) & 0xF) * 100 + ((w3 >> 4) & 0xF) * 10 + (w3 & 0xF)
        try:
            base = datetime(yr, mon, day, tzinfo=UTC)
        except ValueError:
            return None
    if hr > 23 or mi > 59 or s > 59:
        return None
    return base + timedelta(hours=hr, minutes=mi, seconds=s, milliseconds=ms)


def clock(path: str) -> tuple[int, datetime] | None:
    """(rtc, utc) of the first valid time packet: utc(rtc') = utc + (rtc' - rtc) / 10 MHz."""
    year = year_hint(tmats(path))
    for _ch, dt, _f, rtc, body in packets(path):
        if dt == TIME_F1 and (t := _bcd_time(body, year)):
            return rtc, t
    return None


def ms1553(body: bytes, packet_rtc: int) -> Iterator[dict]:
    """1553 F1 messages: rtc, bus, rt, tr ('T'|'R'), sa, words (data), status, errors, rt2rt."""
    count = int.from_bytes(body[:4], "little") & 0xFFFFFF
    pos = 4
    for _ in range(count):
        if pos + 14 > len(body):
            return
        ipts = int.from_bytes(body[pos:pos + 6], "little")  # 48-bit RTC in the 8-byte stamp
        bsw, _gap, length = struct.unpack_from("<HHH", body, pos + 8)
        pos += 14
        raw = body[pos:pos + length]
        pos += length + (length & 1)
        n = len(raw) // 2
        if n < 1:
            continue
        w = struct.unpack(f"<{n}H", raw[:2 * n])
        rt2rt, err = bool(bsw & 0x0800), bool(bsw & 0x1000 or bsw & 0x0400 or bsw & 0x0200)
        cw = w[0]
        rt, tr, sa, wc = cw >> 11, "T" if cw & 0x0400 else "R", (cw >> 5) & 0x1F, (cw & 0x1F) or 32
        if sa in (0, 31):  # mode code: no data words to decode
            data, status = [], w[1] if n > 1 else None
        elif rt2rt:  # CW(rx), CW(tx), SW(tx), data..., SW(rx)
            data, status = list(w[3:3 + wc]), w[2] if n > 2 else None
        elif tr == "T":  # RT → BC: CW, SW, data
            data, status = list(w[2:2 + wc]), w[1] if n > 1 else None
        else:  # BC → RT: CW, data, SW
            data, status = list(w[1:1 + wc]), w[1 + wc] if n > 1 + wc else None
        yield {"rtc": ipts or packet_rtc, "bus": "B" if bsw & 0x2000 else "A", "rt": rt, "tr": tr, "sa": sa,
               "words": data, "status": status, "error": err, "rt2rt": rt2rt}


def reverse8(b: int) -> int:
    return int(f"{b:08b}"[::-1], 2)


def arinc429(body: bytes, packet_rtc: int) -> Iterator[dict]:
    """429 F0 words: rtc, bus, label (octal value, as written in ICDs), sdi, data (bits 11–29), ssm, parity error."""
    count = int.from_bytes(body[:4], "little") & 0xFFFF
    pos, rtc = 4, packet_rtc
    for _ in range(count):
        if pos + 8 > len(body):
            return
        ipdh, word = struct.unpack_from("<II", body, pos)
        pos += 8
        rtc += ipdh & 0xFFFFF  # gap time, 0.1 µs = one RTC tick
        yield {"rtc": rtc, "bus": ipdh >> 24, "pe": bool(ipdh & (1 << 22)),
               "label": reverse8(word & 0xFF),  # 429 sends the label MSB first: stored bit order is reversed
               "sdi": (word >> 8) & 0x3, "data": (word >> 10) & 0x7FFFF, "ssm": (word >> 29) & 0x3}
