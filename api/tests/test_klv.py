"""STANAG 4609 on a real UAS clip ("Day Flight", EON sensor, 2009, FFmpeg samples archive): MISB ST 0601 metadata
decoded from the transport stream, its known deployed-encoder quirk reported (tag 22 in 4 bytes), video ↔ metadata
alignment from the stream clock, and the H.264 video remuxed (stream copy) so a browser plays it."""

import shutil

import pytest
from test_runs import REAL, _setup, stores  # noqa: F401
from test_video import media  # noqa: F401

from app import klv, parsers, worker

TS = REAL / "stanag4609_day_flight.ts"


def test_misb_0601_local_set_decodes_to_a_real_flight():
    (ls,) = list(klv.packets(str(TS)))
    assert ls["checksum_ok"] and ls["t_us"] == 1245257585099653  # 2009-06-17 16:53:05.099653 UTC
    v = {k: x for k, (x, _u) in ls["values"].items()}
    assert v["sensor.lat"] == pytest.approx(54.681323, abs=1e-5) and v["sensor.lon"] == pytest.approx(
        -110.168560, abs=1e-5
    )
    assert v["sensor.alt"] == pytest.approx(1532.27, abs=0.05) and v["platform.heading"] == pytest.approx(
        86.107, abs=0.01
    )
    assert v["frame_center.lat"] == pytest.approx(54.749123, abs=1e-5)
    assert v["sensor.slant_range"] == pytest.approx(10928.6, abs=0.5)
    assert "target.width" not in v and "tag 22 (target.width) is 4 bytes" in ls["issues"][0]
    assert ls["text"]["image_source_sensor"] == "EON"


def test_stream_layout_and_alignment():
    assert parsers.detect("Day Flight.mpg", TS.read_bytes()[:4096]) == "mpegts"
    assert parsers.detect("capture.bin", TS.read_bytes()[:4096]) == "mpegts"  # 0x47 sync every 188 bytes
    assert klv.stream_types(str(TS)) == [0x1B, 0x06]  # H.264 + private-data KLV
    assert klv.video_offset(str(TS)) == pytest.approx(9.75, abs=0.02)  # PTS 19.7 s vs first frame 10.0 s (+1 frame)


def test_checksum_rejects_a_corrupted_set():
    raw = bytearray(TS.read_bytes())
    i = raw.find(klv.UAS_LS_KEY)
    raw[i + 40] ^= 0xFF  # flip one metadata byte
    assert not klv._checksum(bytes(raw[i : i + 18 + raw[i + 17]]))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_ingest_remuxes_video_and_maps_the_footprint(client, as_user, org, media):  # noqa: F811
    lead, pid = _setup(client, as_user, org)
    r = client.post(f"/programs/{pid}/runs", files={"file": ("Day Flight.mpg", TS.read_bytes())}, headers=lead).json()
    assert r["format"] == "mpegts"
    worker.ingest(media.queued[-1])
    d = client.get(f"/runs/{r['id']}", headers=lead).json()
    assert d["status"] == "ready", d["error"]
    assert d["started_at_utc"].startswith("2009-06-17T16:53:05.099") and d["info"]["image_source_sensor"] == "EON"
    vids = client.get(f"/runs/{r['id']}/videos", headers=lead).json()
    assert len(vids) == 1 and vids[0]["offset_s"] == pytest.approx(-9.75, abs=0.02)  # frame 0 is 9.75 s before the KLV
    mp4 = client.get(vids[0]["url"], headers={"Range": "bytes=0-31"})
    assert mp4.status_code == 206 and mp4.content[4:8] == b"ftyp"  # a real MP4 now
    tr = client.get(f"/runs/{r['id']}/tracks", headers=lead).json()
    assert any(t["kind"] == "vehicle" and t["source"] == "sensor" for t in tr["tracks"])
    (fp,) = tr["footprints"]
    assert fp["center"][0] == pytest.approx(54.749123, abs=1e-5) and fp["platform"][2] == pytest.approx(
        1532.27, abs=0.05
    )
