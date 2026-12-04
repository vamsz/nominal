"""Space: CCSDS OEM + TLE on real data, checked against each other. NASA JSC's ISS ephemeris (EME2000) and NORAD's
TLE for the ISS (SGP4, TEME) are two independent sources: after the frame conversions both must put the ISS over the
same ground point. OEM numbers are re-read here with plain str.split, not through the parser."""
import numpy as np
import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import parsers, space, worker

OEM = REAL / "iss_nasa_jsc.oem"
TLE = REAL / "celestrak_stations.tle"


@pytest.fixture(scope="module")
def oem():
    return {c.name: c for c in parsers.parse(str(OEM), "oem")}


@pytest.fixture(scope="module")
def tle():
    return {c.name: c for c in parsers.parse(str(TLE), "tle")}


def test_detected_by_content():
    assert parsers.detect("ephemeris.txt", OEM.read_bytes()[:4096]) == "oem"
    assert parsers.detect("elements.txt", TLE.read_bytes()[:4096]) == "tle"
    assert parsers.detect("iss.oem") == "oem" and parsers.detect("st.tle") == "tle"


def test_oem_state_vectors_as_published(oem):
    rows = [ln.split() for ln in OEM.read_text().splitlines() if ln[:2] == "20" and len(ln.split()) == 7]
    assert len(oem["sat.ISS.x"].v) == len(rows) > 5000
    np.testing.assert_array_equal(oem["sat.ISS.vz"].v, [float(r[6]) for r in rows])
    assert oem["sat.ISS.x"].unit == "km" and oem["sat.ISS.vx"].unit == "km/s"
    assert oem["sat.ISS.x"].t_ns[0] == 1796212800 * 10**9  # 2026-12-02T12:00:00Z
    r = np.sqrt(sum(np.array([float(x[i]) for x in rows]) ** 2 for i in (1, 2, 3)))
    alt = oem["sat.ISS.alt"].v / 1000  # geodetic altitude vs |r| - Earth radius: same band, ISS ~400-440 km
    assert 400 < alt.min() and alt.max() < 450 and abs(np.median(r - 6371 - alt)) < 25
    z = np.array([float(x[3]) for x in rows])
    # J2000 declination peaks at the inclination (51.63) give or take the ~0.14 deg the pole precessed since 2000
    assert np.rad2deg(np.arcsin(np.abs(z) / r)).max() == pytest.approx(51.63, abs=0.2)
    assert 51.70 < np.abs(oem["sat.ISS.lat"].v).max() < 51.85  # geodetic (WGS84) runs ~0.16 deg higher there


def test_tle_checksums_and_names(tle, tmp_path):
    sats = space.read_tles(str(TLE))
    assert len(sats) == 12 and sats[0][0] == "ISS (ZARYA)"
    assert {"sat.ISS_(ZARYA).lat", "sat.CSS_(TIANHE).lat"} <= set(tle)
    bad = TLE.read_text().replace("25544U 98067A   26338", "25544U 98067A   26339", 1)
    (tmp_path / "bad.tle").write_text(bad)
    with pytest.raises(ValueError, match="checksum"):
        list(parsers.parse(str(tmp_path / "bad.tle"), "tle"))


def test_nasa_ephemeris_and_norad_tle_agree_on_the_ground(oem, tle):
    la, lo, t = oem["sat.ISS.lat"].v, oem["sat.ISS.lon"].v, oem["sat.ISS.lat"].t_ns
    tl, tn = tle["sat.ISS_(ZARYA).lat"], tle["sat.ISS_(ZARYA).lon"]
    m = (t >= tl.t_ns[0]) & (t <= tl.t_ns[0] + 6 * 3600 * 10**9)  # first 6 h after the TLE epoch
    assert m.sum() >= 80
    lat2 = np.interp(t[m], tl.t_ns, tl.v)
    lon2 = np.rad2deg(np.interp(t[m], tn.t_ns, np.unwrap(np.deg2rad(tn.v))))
    dlon = (lon2 - lo[m] + 180) % 360 - 180
    km = np.hypot(lat2 - la[m], dlon * np.cos(np.deg2rad(la[m]))) * 111.2
    assert km.max() < 5  # measured 2.0 km: frames, precession and GMST are right (a wrong frame is 40+ km)
    alt2 = np.interp(t[m], tle["sat.ISS_(ZARYA).alt"].t_ns, tle["sat.ISS_(ZARYA).alt"].v)
    assert np.abs(alt2 - oem["sat.ISS.alt"].v[m]).max() < 2000


def test_orbit_upload_end_to_end(client, as_user, org, stores):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", headers=lead, files={"file": (TLE.name, TLE.read_bytes())}).json()
    worker.ingest(stores.queued[-1])
    r = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert r["status"] == "ready", r["error"]
    assert r["format"] == "tle"
    assert r["duration_s"] == pytest.approx(86400, abs=60)
    tracks = client.get(f"/runs/{run['id']}/tracks", headers=lead).json()["tracks"]
    sats = {t["name"]: t for t in tracks if t["kind"] == "satellite"}
    assert "ISS_(ZARYA)" in sats and len(sats) == 12 and max(sats["ISS_(ZARYA)"]["alt"]) > 400_000
