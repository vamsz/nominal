"""Limit checks + formula engine on real signals, each compared with an independent numpy reference.
Signals: 2015 Kenworth T660 J1939 yard drive (engine 100 Hz, wheel speed 10 Hz) and a real PX4 IMU log."""

from pathlib import Path

import numpy as np
import pytest

from app import parsers
from app.checks import evaluate, validate, window_mask
from app.formulas import FormulaError, compile_formula

REAL = Path(__file__).resolve().parents[2] / "testdata" / "real"


@pytest.fixture(scope="module")
def truck():
    ch = {c.name: c for c in parsers.parse(str(REAL / "kenworth_t660_drive.log"), "candump",
                                           str(REAL / "j1939_demo.dbc"))}
    return ch["EEC1.EngineSpeed"], ch["CCVS1.WheelBasedVehicleSpeed"]


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Reference: (start, end) index of every stretch where mask is True — plain loop, no shared code."""
    out, start = [], None
    for i, m in enumerate(mask):
        if m and start is None:
            start = i
        if not m and start is not None:
            out.append((start, i - 1))
            start = None
    return out + ([(start, len(mask) - 1)] if start is not None else [])


def test_min_max_range_on_real_overspeed(truck):
    _, kmh = truck
    assert evaluate("max", None, 55, None, kmh.t_ns, kmh.v).passed  # peak 54.69 km/h
    r = evaluate("max", None, 50, None, kmh.t_ns, kmh.v)
    first = _runs(kmh.v > 50)[0]
    assert not r.passed and r.observed == kmh.v.max() == 54.6875
    assert (r.t0_ns, r.t1_ns) == (kmh.t_ns[first[0]], kmh.t_ns[first[1]])  # first overspeed window
    assert not evaluate("min", 1, None, None, kmh.t_ns, kmh.v).passed  # it stood still (0 km/h) at times
    assert evaluate("range", 0, 60, None, kmh.t_ns, kmh.v).passed


def _window_rate_ref(t_ns, v, w):
    """Reference: slope between the means of [t, t+w) and [t+w, t+2w) for every start sample — plain loop."""
    ts = (t_ns - t_ns[0]) / 1e9
    best = 0.0
    for i in range(len(ts)):
        if ts[i] + 2 * w > ts[-1]:
            break
        a = (ts >= ts[i]) & (ts < ts[i] + w)
        b = (ts >= ts[i] + w) & (ts < ts[i] + 2 * w)
        if a.any() and b.any():
            best = max(best, abs(v[b].mean() - v[a].mean()) / (ts[b].mean() - ts[a].mean()))
    return best


def test_rate_is_windowed_not_raw_slope(truck):
    rpm, _ = truck
    raw = np.abs(np.diff(rpm.v) / (np.diff(rpm.t_ns) / 1e9)).max()  # 26,487 rpm/s: frame-to-frame noise
    n = 3000  # first 30 s keeps the O(n^2) reference fast
    t, v = rpm.t_ns[:n], rpm.v[:n]
    ref = _window_rate_ref(t, v, 0.5)
    r = evaluate("rate", None, ref * 0.9, 0.5, t, v)
    assert not r.passed and r.observed == pytest.approx(ref, rel=1e-9) and r.t0_ns is not None
    assert evaluate("rate", None, ref * 1.01, 0.5, t, v).passed
    auto = evaluate("rate", None, 1e9, None, rpm.t_ns, rpm.v)  # default window: 10 sample intervals = 100 ms
    assert "100 ms" in auto.detail and auto.observed < raw / 10


def test_evaluation_window_on_real_drive(truck):
    rpm, kmh = truck
    whole = evaluate("range", 600, 2100, None, rpm.t_ns, rpm.v)
    assert not whole.passed and whole.observed == 568.5  # idles below 600 rpm while parked
    moving = window_mask(rpm.t_ns, kmh.t_ns, kmh.v, ">", 5)
    held = kmh.v[np.searchsorted(kmh.t_ns, rpm.t_ns, side="right") - 1]
    ok = np.searchsorted(kmh.t_ns, rpm.t_ns, side="right") > 0
    assert np.array_equal(moving, ok & (held > 5))  # zero-order hold of the condition channel
    r = evaluate("range", 600, 2100, None, rpm.t_ns, rpm.v, win=moving)
    assert r.passed and r.observed == rpm.v[moving].min() == 625.25
    none = evaluate("max", None, 1, None, rpm.t_ns, rpm.v, win=np.zeros(len(rpm.v), bool))
    assert none.passed is None and "no samples" in none.detail


def test_duration_on_real_overspeed(truck):
    _, kmh = truck
    stretches = _runs(kmh.v > 50)
    durs = [(kmh.t_ns[b] - kmh.t_ns[a]) / 1e9 for a, b in stretches]
    k = int(np.argmax(durs))
    r = evaluate("duration", None, 50, 5.0, kmh.t_ns, kmh.v)
    assert not r.passed and r.observed == pytest.approx(durs[k])
    assert (r.t0_ns, r.t1_ns) == (kmh.t_ns[stretches[k][0]], kmh.t_ns[stretches[k][1]])
    assert evaluate("duration", None, 50, durs[k] + 1, kmh.t_ns, kmh.v).passed


@pytest.fixture(scope="module")
def flight_yaw():
    """Real PX4 hexacopter: attitude setpoint stops publishing for 69 s mid-flight (46.4 deg before, 57.9 after)."""
    ch = {c.name: c for c in parsers.parse(str(REAL / "px4_v6x_hexa_flight.ulg"), "ulog")}
    return ch["vehicle_attitude_setpoint.yaw_deg"]


def _longest_ref(t: np.ndarray, mask: np.ndarray, max_step: float) -> float:
    """Reference: plain loop; a stretch ends when the mask drops or the next sample is more than max_step later."""
    best, start = 0.0, None
    for i in range(len(t)):
        if mask[i] and start is None:
            start = i
        if start is not None:
            best = max(best, (t[i] - t[start]) / 1e9)
            if i + 1 == len(t) or not mask[i + 1] or t[i + 1] - t[i] > max_step:
                start = None
    return best


def test_duration_splits_at_data_gaps_and_supports_below(flight_yaw):
    y = flight_yaw
    dt = np.diff(y.t_ns)
    max_step = 5 * np.median(dt[dt > 0])
    assert (dt > max_step).sum() >= 1 and dt.max() / 1e9 > 60  # the real 69 s dropout
    for lo, hi, mask in [(None, 40, y.v > 40), (50, None, y.v < 50), (50, 60, (y.v < 50) | (y.v > 60))]:
        r = evaluate("duration", lo, hi, 1.0, y.t_ns, y.v)
        ref = _longest_ref(y.t_ns, mask, max_step)
        assert r.observed == pytest.approx(ref) and r.passed == (ref <= 1.0)
        assert r.observed < dt.max() / 1e9  # the 69 s without data is never counted as time beyond the bound
    assert "below 50" in evaluate("duration", 50, None, 1.0, y.t_ns, y.v).detail
    # Before the fix the stretch above 40 deg ran straight through the dropout:
    edges = _runs(y.v > 40)
    naive = max((y.t_ns[b] - y.t_ns[a]) / 1e9 for a, b in edges)
    assert naive > 69 > evaluate("duration", None, 40, 1.0, y.t_ns, y.v).observed


def test_validate():
    assert validate("range", 5, 1, None)
    assert validate("duration", None, 1, None)
    assert validate("duration", None, None, 1)
    assert validate("duration", 5, 1, 1)
    assert validate("duration", 1, None, 1) is None and validate("duration", 1, 5, 1) is None
    assert validate("nope", 1, 1, 1)
    assert validate("max", None, 3, None) is None
    assert validate("rate", None, 3, 0) and validate("rate", None, 3, 0.01) is None


def test_formula_alignment_on_real_mixed_rates(truck):
    """rpm (100 Hz) ÷ wheel speed (10 Hz): result on the first input's timeline, second input interpolated."""
    rpm, kmh = truck
    data = {"EEC1.EngineSpeed": (rpm.t_ns, rpm.v), "CCVS1.WheelBasedVehicleSpeed": (kmh.t_ns, kmh.v)}
    f = compile_formula("EEC1.EngineSpeed / (CCVS1.WheelBasedVehicleSpeed + 1)")
    assert f.inputs == ["EEC1.EngineSpeed", "CCVS1.WheelBasedVehicleSpeed"]
    t, v = f.evaluate(data.get)
    assert np.array_equal(t, rpm.t_ns)
    ref = rpm.v / (np.interp(rpm.t_ns.astype(float), kmh.t_ns.astype(float), kmh.v) + 1)
    assert np.allclose(v, ref)


def test_formula_integral_rolling_derivative_ch_on_real_data(truck):
    _, kmh = truck
    get = {"CCVS1.WheelBasedVehicleSpeed": (kmh.t_ns, kmh.v)}.get
    _, dist = compile_formula("integral(CCVS1.WheelBasedVehicleSpeed) / 3.6").evaluate(get)
    assert dist[-1] == pytest.approx(np.trapezoid(kmh.v, kmh.t_ns / 1e9) / 3.6, rel=1e-9)  # 2,556.7 m
    _, sm = compile_formula("rolling_mean(CCVS1.WheelBasedVehicleSpeed, 2)").evaluate(get)
    assert kmh.v.min() <= sm.min() and sm.max() <= kmh.v.max() and sm.max() < kmh.v.max()  # smooths the peak
    i = len(kmh.v) // 2
    win = (kmh.t_ns > kmh.t_ns[i] - 2e9) & (kmh.t_ns <= kmh.t_ns[i])
    assert sm[i] == pytest.approx(kmh.v[win].mean(), rel=0.02)
    _, d = compile_formula("derivative(CCVS1.WheelBasedVehicleSpeed) / 3.6").evaluate(get)
    assert np.allclose(d, np.gradient(kmh.v, (kmh.t_ns - kmh.t_ns[0]) / 1e9) / 3.6)  # m/s² (hard braking < 0)
    assert d.min() < -2  # the real ABS stops

    acc = {c.name: c for c in parsers.parse(str(REAL / "sample.ulg"), "ulog")}["sensor_combined.accelerometer_m_s2[2]"]
    get2 = {"sensor_combined.accelerometer_m_s2[2]": (acc.t_ns, acc.v)}.get
    _, g = compile_formula('abs(ch("sensor_combined.accelerometer_m_s2[2]")) / 9.80665').evaluate(get2)
    assert np.allclose(g, np.abs(acc.v) / 9.80665) and np.median(g) == pytest.approx(1.0, abs=0.05)  # ~1 g at rest


@pytest.mark.parametrize("bad", [
    "__import__('os').system('x')", "a.b if 1 else 2", "lambda: 1", "open('x')", "x[0]", "'str' * 3",
    "a < b", "f(x)", "ch(x)", "1 + 2", "sqrt(x, key=1)", "x" * 1001,
])
def test_formula_rejects_unsafe_or_invalid(bad):
    with pytest.raises(FormulaError):
        compile_formula(bad)


def test_formula_missing_input():
    with pytest.raises(FormulaError, match="missing input"):
        compile_formula("EEC1.EngineSpeed * 2").evaluate({}.get)
