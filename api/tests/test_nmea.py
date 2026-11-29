"""NMEA 0183 + AIS on real data: gpsd's real receiver captures (sounder, fishfinder, GPS compass, GNSS) and gpsd's
real AIS sample, whose decoded values were checked by independent decoders (noaadata, Maritec) — our oracle."""

import re

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import nmea, parsers, worker


def oracle():
    """sample.aivdm → [(sentences, {field: value})] for every message that ships with its reference decode."""
    out, sentences, fields = [], [], {}
    for line in (REAL / "ais_gpsd_sample.aivdm").read_text(encoding="utf-8").splitlines():
        if line.startswith("!AIVDM"):
            if fields:
                out.append((sentences, fields))
                sentences, fields = [], {}
            sentences.append(line.split(",b0")[0])  # one sample carries a trailing receiver field
        elif sentences and (m := re.match(r"#\s+([A-Za-z][A-Za-z \-]*?):\s+(.*?)\s*$", line)):
            fields[m.group(1).strip().lower()] = m.group(2).rstrip("|")
        elif line.startswith("# Type") and fields:
            out.append((sentences, fields))
            sentences, fields = [], {}
    if fields:
        out.append((sentences, fields))
    return out


def decode(sentences):
    p = nmea.Parser()
    msg = None
    for s in sentences:
        f = (s[1:s.rindex("*")].split(",") + [""] * 10)
        msg = p._ais(f) or msg
    return msg


def num(fields, *keys):
    for k in keys:
        if k in fields:
            return float(fields[k])
    return None


def test_ais_position_reports_match_reference_decoders():
    checked = 0
    for sentences, f in oracle():
        mtype = int(num(f, "messageid", "message type") or -1)
        if mtype not in (1, 2, 3, 18, 19):
            continue
        m = decode(sentences)
        raw = "speed over ground" in f  # this sample's reference lists speed/course in raw tenths
        assert m["type"] == mtype and m["mmsi"] == int(num(f, "userid", "mmsi"))
        assert m["lon"] == pytest.approx(num(f, "longitude"), abs=1e-6)
        assert m["lat"] == pytest.approx(num(f, "latitude"), abs=1e-6)
        sog, cog = num(f, "sog", "speed over ground"), num(f, "cog", "course over ground")
        assert m["sog_kn"] == pytest.approx(sog / 10 if raw else sog)
        assert m["cog_deg"] == pytest.approx(cog / 10 if raw else cog)
        hdg = num(f, "trueheading", "true heading")
        assert m["heading_deg"] == (None if hdg == 511 else hdg)
        checked += 1
    assert checked >= 7  # every position report in the reference set


def test_ais_static_and_aid_to_navigation_match_reference():
    seen = {}
    for sentences, f in oracle():
        mtype = int(num(f, "messageid", "message type") or -1)
        if mtype in (5, 21, 24):
            seen.setdefault(mtype, []).append((decode(sentences), f))
    ship, f5 = seen[5][0]
    assert (ship["mmsi"], ship["name"], ship["callsign"], ship["destination"]) == (351759000, "EVER DIADEM", "3FOF8",
                                                                                  "NEW YORK")
    assert (ship["ship_type"], ship["to_bow"], ship["to_stern"], ship["draught_m"]) == (70, 225, 70, 12.2)
    aid, f21 = seen[21][0]
    assert aid["name"] == f21["name"] == "CHINA ROSE MURPHY EXPRESS ALERT"  # 20 chars + name extension
    assert aid["lat"] == pytest.approx(float(f21["latitude"]), abs=1e-6)
    a, b = seen[24][0][0], seen[24][1][0]
    assert a["name"] == "PROGUY" and (b["callsign"], b["ship_type"]) == ("TC6163", 60)


def test_checksum_rejects_corrupted_real_sentence():
    good = "!AIVDM,1,1,,A,15RTgt0PAso;90TKcjM8h6g208CQ,0*4A"
    assert nmea.checksum_ok(good) and not nmea.checksum_ok(good.replace("15RT", "15RU"))
    p = nmea.Parser()
    assert p.feed(good.replace("15RT", "15RU"), now_ns=1) == [] and p.bad == 1
    assert p.feed(good, now_ns=1)[0][0] == "ais.371798000.lat"  # live stream: arrival time


def test_real_fishfinder_boat_on_a_lake():
    ch = {c.name: c for c in parsers.parse(str(REAL / "nmea_humminbird_m37.nmea"), "nmea")}
    assert ch["DPT.depth_m"].v.min() == 2.0 and ch["DPT.depth_m"].v.max() == pytest.approx(2.6)
    assert ch["RMC.sog_kn"].v.min() == pytest.approx(5.1) and ch["RMC.lat"].v[0] == pytest.approx(44.4353, abs=1e-3)
    assert "MTW.water_temp_c" in ch and ch["MTW.water_temp_c"].unit == "°C"
    meta = parsers.metadata(str(REAL / "nmea_humminbird_m37.nmea"), "nmea")
    assert meta["nmea"]["date_known"] and meta["utc_offset_ns"] == 0 and meta["nmea"]["bad_checksum"] == 0


def test_real_depth_sounder_without_date_keeps_real_times():
    ch = {c.name: c for c in parsers.parse(str(REAL / "nmea_sounder_dbt.nmea"), "nmea")}
    d = ch["DBT.depth_m"]
    assert len(d.v) == 121 and (d.v.min(), d.v.max()) == (2.3, 2.5)
    assert (d.t_ns[-1] - d.t_ns[0]) / 1e9 == pytest.approx(240)  # 4 minutes of real soundings, 2 s apart
    meta = parsers.metadata(str(REAL / "nmea_sounder_dbt.nmea"), "nmea")
    assert meta["nmea"]["date_known"] is False and "utc_offset_ns" not in meta  # no absolute start claimed


def test_real_gps_compass_heading_and_untimed_autopilot_refused():
    ch = {c.name: c for c in parsers.parse(str(REAL / "nmea_hemisphere_compass.nmea"), "nmea")}
    assert ch["HDT.heading_deg"].v.min() == pytest.approx(274.04) and ch["HDT.heading_deg"].unit == "deg"
    with pytest.raises(ValueError, match="no timed NMEA samples"):  # pypilot capture has no clock: never invent one
        list(parsers.parse(str(REAL / "nmea_pypilot.nmea"), "nmea"))


def test_detect_sniffs_nmea_vs_candump():
    head = (REAL / "nmea_sounder_dbt.nmea").read_bytes()[:4096]
    assert parsers.detect("sounder.log", head) == "nmea"
    assert parsers.detect("truck.log", (REAL / "kenworth_t660_drive.log").read_bytes()[:4096]) == "candump"
    assert parsers.detect("boat.nmea") == "nmea"


def test_upload_nmea_run_with_track(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    r = client.post(f"/programs/{pid}/runs", headers=lead, files={
        "file": ("fishfinder.log", (REAL / "nmea_humminbird_m37.nmea").read_bytes())}).json()
    assert r["format"] == "nmea"
    worker.ingest(stores.queued[-1])
    run = client.get(f"/runs/{r['id']}", headers=lead).json()
    assert run["status"] == "ready", run["error"]
    assert run["started_at_utc"].startswith("20")  # real UTC date from RMC/ZDA
    (tr,) = client.get(f"/runs/{r['id']}/tracks", headers=lead).json()["tracks"]
    assert tr["kind"] == "vehicle" and tr["source"] in ("GGA", "RMC")
