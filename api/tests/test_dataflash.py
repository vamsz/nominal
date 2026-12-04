"""ArduPilot DataFlash (.bin): real ArduPlane 3.7.1 flight (NTUA UnATRaP, Greece 2017-07-10, CC BY 4.0), first 12 MB.
The expected values come from a byte walker written here from the DataFlash format (FMT records + struct), not from
pymavlink, which is what the parser under test uses."""
import struct
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from test_runs import _setup, stores  # noqa: F401

from app import parsers, worker

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real"
BIN = REAL / "ardupilot_plane_20170710.bin"
PARAM = REAL / "ardupilot_plane_20170710.param"
# DataFlash format letters -> (struct code, scale)
CODES = {"b": "b", "B": "B", "M": "B", "h": "h", "H": "H", "i": "i", "I": "I", "f": "f", "d": "d", "q": "q", "Q": "Q",
         "n": "4s", "N": "16s", "Z": "64s", "c": "h", "C": "H", "e": "i", "E": "I", "L": "i", "a": "64s"}
SCALE = {"c": 0.01, "C": 0.01, "e": 0.01, "E": 0.01, "L": 1e-7}


def walk(path: Path, keep=("GPS", "ATT")):
    """-> counts per message name, rows per name {col: [values]}, only for the messages we compare."""
    b, i, fmts = path.read_bytes(), 0, {128: (89, "FMT", "BBnNZ", ["Type", "Length", "Name", "Format", "Labels"])}
    counts, rows = Counter(), {k: [] for k in keep}
    while i + 3 <= len(b):
        if b[i] != 0xA3 or b[i + 1] != 0x95:
            i += 1
            continue
        t = b[i + 2]
        if t not in fmts or i + fmts[t][0] > len(b):
            break
        length, name, fmt, cols = fmts[t]
        body = b[i + 3:i + length]
        vals = struct.unpack("<" + "".join(CODES[c] for c in fmt), body)
        vals = [v.split(b"\0")[0].decode("latin-1") if isinstance(v, bytes) else v * SCALE.get(c, 1)
                for v, c in zip(vals, fmt, strict=True)]
        if t == 128:
            ftype, flen, fname, ffmt, flab = vals
            fmts[int(ftype)] = (int(flen), fname, ffmt, flab.split(","))
        else:
            counts[name] += 1
            if name in rows:
                rows[name].append(dict(zip(cols, vals, strict=True)))
        i += length
    return counts, rows


@pytest.fixture(scope="module")
def ref():
    return walk(BIN)


@pytest.fixture(scope="module")
def chans():
    return {c.name: c for c in parsers.parse(str(BIN), "dataflash")}


def test_sniff_by_magic_and_extension():
    assert parsers.detect("whatever.bin", BIN.read_bytes()[:4096]) == "dataflash"
    assert parsers.detect("renamed.dat", BIN.read_bytes()[:4096]) == "dataflash"


def test_counts_and_values_match_independent_decode(chans, ref):
    counts, rows = ref
    assert counts["GPS"] > 100 and counts["ATT"] > 1000 and counts["IMU"] > 5000
    for name in ("GPS", "ATT", "IMU"):  # every message the log holds is a sample of every numeric channel of its type
        col = next(c for c in chans if c.startswith(name + "."))
        assert len(chans[col].v) == counts[name], name
    lat = np.array([r["Lat"] for r in rows["GPS"]])
    np.testing.assert_allclose(chans["GPS.Lat"].v, lat, rtol=0, atol=1e-9)
    np.testing.assert_allclose(chans["ATT.Roll"].v, [r["Roll"] for r in rows["ATT"]], rtol=0, atol=1e-6)
    assert 38.4 < lat[0] < 38.6 and 23.0 < rows["GPS"][0]["Lng"] < 23.3  # Euboea, Greece
    assert "GPS.TimeUS" not in chans and "ATT.TimeUS" not in chans  # time bookkeeping is not a signal


def test_time_is_absolute_utc_from_gps_week_and_ms(chans, ref):
    g = ref[1]["GPS"][0]
    utc = 315964800 + g["GWk"] * 604800 + g["GMS"] / 1000 - 18  # GPS epoch, 18 leap seconds in 2017
    assert chans["GPS.Lat"].t_ns[0] / 1e9 == pytest.approx(utc, abs=1e-3)
    assert utc == pytest.approx(1499681901.6, abs=0.1)  # 2017-07-10 10:18:21 UTC
    assert (np.diff(chans["GPS.Lat"].t_ns) > 0).all()


def test_metadata_firmware_and_events():
    meta = parsers.metadata(str(BIN), "dataflash")
    assert meta["info"]["sys_name"] == "ArduPilot" and "ArduPlane V3.7.1" in meta["info"]["ver_sw"]
    assert meta["utc_offset_ns"] == 0
    assert any("ArduPlane V3.7.1" in e["text"] for e in meta["events"])


def test_real_flight_end_to_end(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={"file": (BIN.name, BIN.read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    r = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert r["status"] == "ready", r["error"]
    assert r["info"]["sys_name"] == "ArduPilot" and r["events"]
    alt = next(c for c in r["channels"] if c["name"] == "GPS.Alt")
    assert alt["v_min"] < 100 < 190 < alt["v_max"]  # on the ground at ~97 m, then the real climb (+100 m)
    assert r["duration_s"] > 300 and len(r["channels"]) == 368
