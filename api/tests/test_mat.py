"""MATLAB .mat import. Real data: UAV-FD (Univ. Politecnica delle Marche, Zenodo 7648996, CC BY 4.0), hexarotor with a
10 % chipped blade on motor 4, ArduCopter 4.4, as exported by Mission Planner (matrix IMU_0 + IMU_label column names).
Expected values come from a MAT v5 reader written here from the file format spec (tags, zlib, miMATRIX), not scipy."""
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest
from test_runs import _setup, stores  # noqa: F401

from app import parsers, worker

MAT = Path(__file__).resolve().parents[2] / "testdata" / "real" / "uavfd_fault_m4_10.mat"
_DT = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 9: "f8", 12: "i8", 13: "u8", 16: "u1", 17: "u2"}


def _elements(b: bytes):
    i = 0
    while i + 8 <= len(b):
        t, n = struct.unpack_from("<II", b, i)
        if t >> 16:  # small data element: 2-byte size, type, data in the same 8 bytes
            t, n, data, i = t & 0xFFFF, t >> 16, b[i + 4:i + 4 + (t >> 16)], i + 8
        else:
            data, i = b[i + 8:i + 8 + n], i + 8 + n + (0 if t == 15 else -n % 8)  # compressed: no padding
        yield t, data


def _matrix(data: bytes):
    """miMATRIX -> (name, value): numeric -> 2-D array, char -> str, cell -> list."""
    els = list(_elements(data))
    cls = struct.unpack_from("<I", els[0][1])[0] & 0xFF
    dims = np.frombuffer(els[1][1], "<i4")
    name = els[2][1].decode()
    if cls == 1:  # cell
        return name, [_matrix(d)[1] for t, d in els[3:] if t == 14]
    t, d = els[3]
    v = np.frombuffer(d, "<" + _DT[t])
    if cls == 4:  # char
        return name, "".join(map(chr, v))
    return name, v.astype(np.float64).reshape(dims, order="F")


def read_v5(path: Path) -> dict:
    b, out = path.read_bytes(), {}
    assert b[126:128] == b"IM"  # little-endian file
    for t, d in _elements(b[128:]):
        if t == 15:
            t, d = next(_elements(zlib.decompress(d)))
        if t == 14:
            name, v = _matrix(d)
            out[name] = v
    return out


@pytest.fixture(scope="module")
def ref():
    return read_v5(MAT)


@pytest.fixture(scope="module")
def chans():
    return {c.name: c for c in parsers.parse(str(MAT), "mat")}


def test_detected_by_header():
    assert parsers.detect("flight.mat", MAT.read_bytes()[:4096]) == "mat"
    assert parsers.detect("renamed.bin", MAT.read_bytes()[:4096]) == "mat"


@pytest.mark.parametrize("var,col,name", [("IMU_0", "AccZ", "IMU.AccZ"), ("IMU_2", "GyrX", "IMU[2].GyrX"),
                                          ("ESC_3", "RPM", "ESC[3].RPM"), ("GPS_0", "Lat", "GPS.Lat"),
                                          ("ATT", "Roll", "ATT.Roll")])
def test_labelled_matrices_match_independent_decode(chans, ref, var, col, name):
    labels = [str(x) for x in ref[var.rsplit("_", 1)[0] + "_label" if var[-1].isdigit() else var + "_label"]]
    a = ref[var]
    np.testing.assert_array_equal(chans[name].v, a[:, labels.index(col)])
    np.testing.assert_array_equal(chans[name].t_ns, (a[:, labels.index("TimeUS")] * 1000).astype(np.int64))
    assert "IMU.LineNo" not in chans and "IMU.TimeUS" not in chans and "IMU[2].I" not in chans


def test_three_imus_are_three_channels(chans, ref):
    assert len(chans["IMU.AccX"].v) == ref["IMU_0"].shape[0] == 36213 and "IMU[1].AccX" in chans
    assert 43.5 < chans["GPS.Lat"].v.max() < 43.7 and 13.4 < chans["GPS.Lng"].v.max() < 13.6  # Ancona, Italy


def test_metadata_utc_from_gps_and_messages(ref):
    meta = parsers.metadata(str(MAT), "mat")
    g = ref["GPS_0"][ref["GPS_0"][:, 5] > 0][0]  # columns: LineNo TimeUS I Status GMS GWk
    utc_ns = (315964800 + g[5] * 604800 + g[4] / 1000 - 18) * 1e9
    assert meta["utc_offset_ns"] == pytest.approx(utc_ns - g[1] * 1000, abs=1e6)
    texts = [e["text"] for e in meta["events"]]
    assert any(t.startswith("ArduCopter V4.4.0") for t in texts) and meta["info"]["ver_sw"].startswith("ArduCopter")


def test_plain_matlab_vectors_with_time(tmp_path):
    """The other common shape: workspace vectors + a time vector (MATLAB `save`). Real values: UAV-FD IMU columns."""
    from scipy.io import savemat

    a = read_v5(MAT)["IMU_0"]
    t = (a[:, 1] - a[0, 1]) / 1e6
    savemat(tmp_path / "ws.mat", {"time": t[:, None], "acc_z": a[:, 8], "gyro": a[:, 3:6], "note": "bench run"})
    got = {c.name: c for c in parsers.parse(str(tmp_path / "ws.mat"), "mat")}
    assert set(got) == {"acc_z", "gyro[0]", "gyro[1]", "gyro[2]"}
    np.testing.assert_array_equal(got["gyro[1]"].v, a[:, 4])
    np.testing.assert_array_equal(got["acc_z"].t_ns, np.rint(t * 1e9).astype(np.int64))


def test_no_time_base_is_a_clear_error(tmp_path):
    from scipy.io import savemat

    savemat(tmp_path / "x.mat", {"k": np.arange(5.0)})
    with pytest.raises(ValueError, match="time"):
        list(parsers.parse(str(tmp_path / "x.mat"), "mat"))


def test_real_flight_end_to_end(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={"file": (MAT.name, MAT.read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    r = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert r["status"] == "ready", r["error"]
    assert r["format"] == "mat" and any(c["name"] == "ESC[3].RPM" for c in r["channels"])
    tr = client.get(f"/runs/{run['id']}/tracks", headers=lead).json()["tracks"]
    assert tr and 43.5 < min(tr[0]["lat"]) < 43.7
