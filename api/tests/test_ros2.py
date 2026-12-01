"""ROS 2 bags (MCAP + SQLite3) against a real recording: the nUWAy2 autonomous shuttle (testdata/real/nuway_shuttle_*).
Expected values were read from the bag with rosbags' own reader (message counts, first NavSatFix fix)."""

from pathlib import Path

import numpy as np
import pytest

from app import parsers, tracks

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real"
BAGS = [REAL / "nuway_shuttle_120s.mcap", REAL / "nuway_shuttle_120s.db3"]


def test_detect_ros2_bags():
    assert parsers.detect("drive.mcap") == "ros2" and parsers.detect("drive_0.db3") == "ros2"
    head = (REAL / "nuway_shuttle_120s.mcap").read_bytes()[:64]
    assert parsers.detect("upload.bin", head) == "ros2"  # MCAP magic, whatever the name


@pytest.mark.parametrize("bag", BAGS, ids=["mcap", "sqlite3"])
def test_ros2_real_shuttle_bag(bag):
    chans = {c.name: c for c in parsers.parse(str(bag), "ros2")}
    lat, lon = chans["/imu/nav_sat_fix.latitude"], chans["/imu/nav_sat_fix.longitude"]
    assert len(lat.v) == 596 and lat.unit == "deg" and lon.unit == "deg"
    assert lat.v[0] == pytest.approx(-31.594192047) and lon.v[0] == pytest.approx(115.671598749)  # Perth, WA
    assert lat.t_ns[0] == 1725329154_709687846  # sensor time (header.stamp), not the recorder's receive time
    gz = chans["/imu/data.angular_velocity.z"]
    assert len(gz.v) == 2985 and gz.unit == "rad/s" and np.all(np.diff(gz.t_ns) >= 0)
    assert chans["/imu/data.linear_acceleration.z"].unit == "m/s^2"
    assert abs(np.median(chans["/imu/data.linear_acceleration.z"].v)) == pytest.approx(9.8, abs=0.3)  # gravity
    yaw = chans["/imu/data.orientation.yaw_deg"]  # derived from the quaternion, raw x/y/z/w kept beside it
    assert yaw.unit == "deg" and np.all(np.abs(yaw.v) <= 180) and "/imu/data.orientation.w" in chans
    assert len(chans["/sbg/ekf_nav.latitude"].v) == 5970  # custom sbg_driver type, decoded from the bag's schema
    assert len(chans["/odometry/global.twist.twist.linear.x"].v) == 2860
    assert "/imu/nav_sat_fix.position_covariance[0]" in chans  # small fixed arrays: one channel per element
    assert not any("pose.covariance" in n for n in chans)  # 6x6 covariances: noise, skipped
    assert not any(n.endswith(("header.stamp.sec", "STATUS_FIX")) for n in chans)  # bookkeeping + constants


def test_mcap_and_sqlite3_give_identical_channels():
    a, b = ({c.name: c for c in parsers.parse(str(p), "ros2")} for p in BAGS)
    assert a.keys() == b.keys()
    for n in a:
        assert np.array_equal(a[n].t_ns, b[n].t_ns) and np.array_equal(a[n].v, b[n].v), n


def test_ros2_metadata_and_map_track():
    meta = parsers.metadata(str(BAGS[0]), "ros2")
    assert meta["utc_offset_ns"] == 0  # ROS time is already Unix epoch
    assert meta["info"]["topics"] == "5" and meta["info"]["storage"] == "mcap"
    names = [c.name for c in parsers.parse(str(BAGS[0]), "ros2")]
    assert any(s[0] == "/imu/nav_sat_fix" for s in tracks.find_sources(names))
