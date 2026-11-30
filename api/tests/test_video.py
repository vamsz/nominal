"""Video Sync on real GoPro recordings (gopro/gpmf-parser samples): GPMF telemetry decoded from the MP4, the MP4
streamed back with HTTP Range through a signed link, and range videos attached to any run with an offset."""

import time
from datetime import UTC, datetime

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401

from app import gpmf, storage, video, worker


def test_karma_drone_imu_is_real_physics():
    g = gpmf.parse(str(REAL / "karma_drone.mp4"))
    ch = g["channels"]
    assert g["duration_s"] == pytest.approx(12.08, abs=0.01)
    assert {"accl.z_ms2", "accl.x_ms2", "accl.y_ms2", "gyro.z_rads", "gyro.x_rads", "gyro.y_rads"} <= set(ch)
    t, z, unit = ch["accl.z_ms2"]
    assert unit == "m/s²" and len(z) == 2397  # ~200 Hz over 12 s
    assert sum(z) / len(z) == pytest.approx(9.81, abs=0.8)  # the camera mostly feels gravity on its Z axis
    assert t == sorted(t) and t[-1] < 13.5
    assert not any(k.startswith("gps.") for k in ch)  # no GPS fix in this clip → no invented positions


def test_hero6_gps_track_and_utc():
    g = gpmf.parse(str(REAL / "gopro_hero6_gps.mp4"))
    lat, lon = g["channels"]["gps.lat_deg"][1], g["channels"]["gps.lon_deg"][1]
    t = g["channels"]["gps.lat_deg"][0]
    # the receiver reports GPSF=0 (no fix) from 2 s to 14 s: those 218 positions are dropped, never shown
    assert len(lat) == 199 and not any(2.5 < x < 14 for x in t)
    assert 33.12 < min(lat) < max(lat) < 33.14 and -117.34 < min(lon) < max(lon) < -117.29
    speed = g["channels"]["gps.speed_2d_ms"][1]
    assert max(speed) == pytest.approx(3.114, abs=0.01)  # the 7.5 m/s readings were during the no-fix stretch
    assert g["device"] == "Hero6 Black"
    assert abs(g["utc_start"] - datetime(2018, 1, 24, 19, 27, 58, tzinfo=UTC)).total_seconds() < 2


class FakeObj:
    def __init__(self, data):
        self.data = data

    def stream(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i:i + n]

    def close(self):
        pass

    def release_conn(self):
        pass


@pytest.fixture
def media(monkeypatch, stores):  # noqa: F811
    class M:
        def get_object(self, bucket, key, offset=0, length=0):
            return FakeObj(stores.objects[key][offset:offset + length])
    monkeypatch.setattr(storage, "minio", lambda: M())
    return stores


def test_gopro_run_plays_its_own_video_in_sync(client, as_user, org, media):
    lead, pid = _setup(client, as_user, org)
    raw = (REAL / "gopro_hero6_gps.mp4").read_bytes()
    run = client.post(f"/programs/{pid}/runs", files={"file": ("GOPR0001.MP4", raw)}, headers=lead).json()
    assert run["format"] == "gopro"
    worker.ingest(media.queued[0])
    d = client.get(f"/runs/{run['id']}", headers=lead).json()
    assert d["status"] == "ready", d["error"]
    assert d["started_at_utc"].startswith("2018-01-24T19:27")
    assert {"gps.lat_deg", "gps.lon_deg", "accl.z_ms2"} <= {c["name"] for c in d["channels"]}
    tracks = client.get(f"/runs/{run['id']}/tracks", headers=lead).json()
    assert any(t["kind"] == "vehicle" for t in tracks["tracks"])

    vids = client.get(f"/runs/{run['id']}/videos", headers=lead).json()
    assert len(vids) == 1 and vids[0]["offset_s"] == 0 and vids[0]["size"] == len(raw)
    url = vids[0]["url"]
    part = client.get(url, headers={"Range": "bytes=100-1123"})  # no bearer: the signed link is the grant
    assert part.status_code == 206 and part.content == raw[100:1124]
    assert part.headers["content-range"] == f"bytes 100-1123/{len(raw)}" and part.headers["content-type"] == "video/mp4"
    assert client.get(url, headers={"Range": "bytes=-16"}).content == raw[-16:]
    assert client.get(url[:-4] + "AAAA").status_code == 403  # tampered
    assert client.get(url, headers={"Range": f"bytes={len(raw)}-"}).status_code == 416


def test_signed_link_expires():
    tok = video.sign("k", 10, "video/mp4", now=time.time() - video.LINK_TTL_S - 1)
    with pytest.raises(Exception) as e:
        video.verify(tok)
    assert e.value.status_code == 403


def test_attach_range_video_to_a_flight_with_offset(client, as_user, org, media):
    lead, pid = _setup(client, as_user, org)
    run = client.post(f"/programs/{pid}/runs", files={"file": ("f.ulg", (REAL / "sample.ulg").read_bytes())},
                      headers=lead).json()
    cam = (REAL / "karma_drone.mp4").read_bytes()
    r = client.post(f"/runs/{run['id']}/videos", files={"file": ("range_cam.mp4", cam)}, data={"offset_s": "12.5"},
                    headers=lead)
    assert r.status_code == 201, r.text
    assert r.json()["offset_s"] == 12.5 and r.json()["index"] == 0
    assert client.post(f"/runs/{run['id']}/videos", files={"file": ("again.mp4", cam)}, headers=lead).status_code == 409
    assert client.post(f"/runs/{run['id']}/videos", files={"file": ("notes.mp4", b"hello world, not a video")},
                       headers=lead).status_code == 415
    p = client.patch(f"/runs/{run['id']}/videos/0", json={"offset_s": -3.25}, headers=lead)
    assert p.status_code == 200 and p.json()["offset_s"] == -3.25
    assert client.get(f"/runs/{run['id']}/videos", headers=lead).json()[0]["offset_s"] == -3.25

    ana = as_user(org, "ana", "analyst")
    client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert client.get(f"/runs/{run['id']}/videos", headers=ana).status_code == 200  # analysts watch
    assert client.patch(f"/runs/{run['id']}/videos/0", json={"offset_s": 1}, headers=ana).status_code == 403  # not edit
    audit = client.get("/audit", headers=as_user(org, "adm", "org_admin")).json()
    assert {"video.attach", "video.offset"} <= {a["action"] for a in audit}
