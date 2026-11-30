"""IRIG 106 Chapter 10 on real recorder files (atac/pychapter10 test data): a KC-135 ops check on a Heim D200 and a
Heim GSS-100 recording. Oracle: the aircraft's own ARINC 429 air data / inertial labels, decoded with the public
ARINC 429 label table, put it on the ramp at Edwards AFB (34.92 N, 117.89 W, field elevation 2302 ft)."""

import io

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import icd, parsers, worker

KC135, GSS = REAL / "ch10_kc135_d200_opscheck.c10", REAL / "ch10_heim_gss100.c10"


def chans(path, rows=None):
    return {c.name: c for c in parsers.parse(str(path), "ch10", icd_rows=rows or [])}


def test_detect_and_tmats():
    assert parsers.detect("rec.ch10", KC135.read_bytes()[:4096]) == "ch10"
    assert parsers.detect("whatever.bin", KC135.read_bytes()[:4096]) == "ch10"  # sync 0xEB25
    meta = parsers.metadata(str(KC135), "ch10")
    assert meta["info"] == {"program": "D200-KC135OPSCK", "test": "D200-KC135OPSCK", "recorder": "Heim",
                            "recorder_model": "D200F-0-0", "irig106": "06"}
    assert meta["utc_offset_ns"] == 0 and "R-1\\TC1:SSR" in meta["tmats"]


def test_kc135_air_data_puts_it_at_edwards():
    c = chans(KC135)
    lat, lon = c["429.L310.sdi1.latitude"].v, c["429.L311.sdi3.longitude"].v
    assert lat[0] == pytest.approx(34.92, abs=0.01) and lon[0] == pytest.approx(-117.89, abs=0.01)
    for sdi in (0, 1, 2):  # three air data computers agree, ~300 ft under field elevation on pressure altitude
        assert 2280 <= c[f"429.L204.sdi{sdi}.baro_corrected_altitude"].v.mean() <= 2290
        assert 1975 <= c[f"429.L203.sdi{sdi}.pressure_altitude"].v.mean() <= 1990
    assert abs(c["429.L324.sdi0.pitch_angle"].v).max() < 1 and abs(c["429.L325.sdi0.roll_angle"].v).max() < 1  # parked
    t0 = c["429.L203.sdi0.pressure_altitude"].t_ns[0]
    assert str(__import__("numpy").datetime64(int(t0), "ns"))[:19] == "2011-12-09T16:47:12"  # IRIG time packet


def test_raw_bus_traffic_is_kept_without_an_icd():
    c = chans(KC135)
    words = [n for n in c if n.startswith("1553.")]
    assert len({n.rsplit(".", 1)[0] for n in words}) >= 100  # every RT/SA message seen
    assert all(c[n].unit == "raw" for n in words)
    assert "429.L101.sdi1.raw" in c


def test_ssm_and_parity_gate_engineering_values():
    c = chans(GSS)
    # label 212 on this recorder is in functional-test SSM: raw yes, an "altitude rate" measurement no
    assert "429.L212.sdi0.raw" in c and "429.L212.sdi0.altitude_rate" not in c


def test_1553_icd_decodes_bits_with_scale():
    c = chans(GSS)
    raw = c["1553.RT01R.SA11.w05"].v
    rows = icd.parse_csv("type,name,unit,rt,tr,sa,word,lsb,msb,encoding,scale,offset\n"
                         "1553,w5_low_byte,count,1,R,11,5,0,7,unsigned,1,0\n"
                         "1553,w5_signed_x0.5,unit,1,R,11,5,0,15,signed,0.5,10\n")
    d = chans(GSS, rows)
    assert list(d["1553.RT01R.SA11.w5_low_byte"].v) == [int(x) & 0xFF for x in raw]
    signed = [(int(x) - 65536 if int(x) & 0x8000 else int(x)) * 0.5 + 10 for x in raw]
    assert list(d["1553.RT01R.SA11.w5_signed_x0.5"].v) == signed
    with pytest.raises(ValueError, match="line 2"):
        icd.parse_csv("type,name,rt\n1553,x,1\n")


def test_ch10_upload_icd_and_reparse(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    r = client.post(f"/programs/{pid}/runs", files={"file": (KC135.name, KC135.read_bytes())}, headers=lead)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    worker.ingest(stores.queued[-1])
    d = client.get(f"/runs/{rid}", headers=lead).json()
    assert d["status"] == "ready", d["error"]
    assert d["started_at_utc"].startswith("2011-12-09T16:47:12")
    names = {c["name"] for c in d["channels"]}
    assert "429.L310.sdi1.latitude" in names and "1553.RT02R.SA01.icd_first_word" not in names

    up = client.post(f"/programs/{pid}/icds", files={"file": ("icd.csv", io.BytesIO(
        b"type,name,unit,rt,tr,sa,word,encoding,scale\n1553,icd_first_word,count,2,R,1,1,unsigned,1\n"))},
        data={"name": "KC-135 bus A"}, headers=lead)
    assert up.status_code == 201, up.text
    assert client.post(f"/runs/{rid}/reparse", headers=lead).status_code in (200, 202)
    worker.ingest(stores.queued[-1])
    names = {c["name"] for c in client.get(f"/runs/{rid}", headers=lead).json()["channels"]}
    assert "1553.RT02R.SA01.icd_first_word" in names
    lst = client.get(f"/programs/{pid}/icds", headers=lead).json()
    assert [i["name"] for i in lst["icds"]] == ["KC-135 bus A"] and len(lst["standard_429"]) == 18
    bad = client.post(f"/programs/{pid}/icds", files={"file": ("x.csv", b"type,name\n429,alt\n")},
                      data={"name": "bad"}, headers=lead)
    assert bad.status_code == 422 and "octal label" in bad.json()["detail"]
    ana = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert client.post(f"/programs/{pid}/icds", files={"file": ("x.csv", b"x")}, data={"name": "n"},
                       headers=ana).status_code == 403
    assert client.get("/icd-template.csv", headers=ana).text.startswith("type,name,unit")
    assert client.get("/icd-template.csv").status_code == 401
