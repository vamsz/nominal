"""Long-format CSV (channel, timestamp, value): how ESA / NASA / InfluxDB exports ship telemetry. Real data: ESA OPS-SAT
(in orbit) OPSSAT-AD segments, CC BY 4.0. Expected values come from the csv module, not from the parser under test."""
import csv
import statistics
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import parsers

OPSSAT = Path(__file__).resolve().parents[2] / "testdata" / "real" / "opssat_ad_segments.csv"


def _reference():
    ref = defaultdict(list)
    with open(OPSSAT, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            t = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).astimezone(UTC)
            ref[r["channel"]].append((t, float(r["value"])))
    return ref


def test_sniff_and_parse_real_opssat_long_format():
    assert parsers.detect("segments.csv", OPSSAT.read_bytes()[:4096]) == "csv"
    got = {c.name: c for c in parsers.parse(str(OPSSAT), "csv")}
    ref = _reference()
    assert set(got) == set(ref) and len(got) == 9
    for name, rows in ref.items():
        c = got[name]
        assert len(c.v) == len(rows)
        assert c.v.min() == min(v for _, v in rows) and c.v.max() == max(v for _, v in rows)
        assert c.t_ns[0] == int(min(t for t, _ in rows).timestamp() * 1e9)
        assert statistics.fmean(c.v) == pytest.approx(statistics.fmean(v for _, v in rows), rel=1e-9)
        assert (c.t_ns[1:] >= c.t_ns[:-1]).all()  # time-ordered, even where segments were listed out of order


def test_wide_csv_still_wide():
    sample = OPSSAT.parent / "sample_imu.csv"
    assert len(list(parsers.parse(str(sample), "csv"))) == 6


def test_zoned_iso_times_give_the_utc_start(tmp_path):
    """'...Z' times are wall-clock UTC: the run keeps its date. Seconds or zone-less times claim nothing."""
    assert parsers.metadata(str(OPSSAT), "csv") == {"utc_offset_ns": 0}
    assert parsers.metadata(str(OPSSAT.parent / "sample_imu.csv"), "csv") == {}  # seconds since boot
    rows = OPSSAT.read_text(encoding="utf-8").splitlines()[:3]
    wide = tmp_path / "yamcs_export.csv"  # Yamcs exportParameterValues layout, real OPS-SAT samples
    wide.write_text("Time,/opssat/CADC0872\n" + "\n".join(f"{r.split(',')[1]},{r.split(',')[2]}" for r in rows[1:]))
    assert parsers.metadata(str(wide), "csv") == {"utc_offset_ns": 0}
    naive = tmp_path / "naive.csv"
    naive.write_text("Time,v\n" + "\n".join(f"{r.split(',')[1][:-1]},{r.split(',')[2]}" for r in rows[1:]))
    assert parsers.metadata(str(naive), "csv") == {}
