import numpy as np
import pytest

from app.checks import evaluate, validate
from app.formulas import FormulaError, compile_formula

T = np.arange(0, 1000, dtype=np.int64) * 10_000_000  # 100 Hz for 10 s


def test_min_max_range():
    v = np.sin(np.arange(1000) / 100)
    assert evaluate("max", None, 1.01, None, T, v).passed
    r = evaluate("max", None, 0.9, None, T, v)
    assert not r.passed and r.observed == pytest.approx(1.0, abs=1e-3)
    assert r.t0_ns < r.t1_ns  # first violation window around the first peak
    assert 1.0 < r.t0_ns / 1e9 < 1.6 < r.t1_ns / 1e9 < 2.2
    assert not evaluate("min", -0.5, None, None, T, v).passed
    assert evaluate("range", -1.01, 1.01, None, T, v).passed
    assert not evaluate("range", -2, 0.5, None, T, v).passed


def test_rate():
    v = np.concatenate([np.zeros(500), np.full(500, 10.0)])  # step of 10 in one 10 ms sample → 1000 /s
    r = evaluate("rate", None, 100, None, T, v)
    assert not r.passed and r.observed == pytest.approx(1000)
    assert r.t0_ns == T[500]
    assert evaluate("rate", None, 2000, None, T, v).passed


def test_duration():
    v = np.zeros(1000)
    v[100:150] = 5   # 0.49 s above
    v[400:700] = 5   # 2.99 s above — the longest
    r = evaluate("duration", None, 1, 1.0, T, v)
    assert not r.passed and r.observed == pytest.approx(2.99)
    assert (r.t0_ns, r.t1_ns) == (T[400], T[699])
    assert evaluate("duration", None, 1, 3.5, T, v).passed


def test_validate():
    assert validate("range", 5, 1, None)
    assert validate("duration", None, 1, None)
    assert validate("nope", 1, 1, 1)
    assert validate("max", None, 3, None) is None


def test_formula_arithmetic_and_alignment():
    t_fast, t_slow = T, T[::10]
    data = {"battery_status.voltage_v": (t_fast, np.full(1000, 24.0)), "Battery.Current": (t_slow, np.arange(100.0))}
    f = compile_formula("battery_status.voltage_v * Battery.Current")
    assert f.inputs == ["battery_status.voltage_v", "Battery.Current"]
    t, v = f.evaluate(data.get)
    assert len(t) == 1000  # first input's timeline
    assert v[0] == 0 and v[10] == pytest.approx(24.0) and v[5] == pytest.approx(12.0)  # interpolated current


def test_formula_integral_rolling_derivative_ch():
    thrust = np.where((T >= 1e9) & (T < 4e9), 1200.0, 0.0)
    get = {"MotorStatus.Thrust": (T, thrust), "Pitot [raw]": (T, np.arange(1000.0))}.get
    _, impulse = compile_formula("integral(MotorStatus.Thrust)").evaluate(get)
    assert impulse[-1] == pytest.approx(3600, rel=0.01)  # 1200 N × 3 s
    _, sm = compile_formula("rolling_mean(MotorStatus.Thrust, 0.5)").evaluate(get)
    assert sm.max() == pytest.approx(1200) and 0 < sm[110] < 1200
    _, d = compile_formula('derivative(ch("Pitot [raw]")) * 2 + abs(-pi)').evaluate(get)
    assert d[500] == pytest.approx(200 + np.pi)


@pytest.mark.parametrize("bad", [
    "__import__('os').system('x')", "a.b if 1 else 2", "lambda: 1", "open('x')", "x[0]", "'str' * 3",
    "a < b", "f(x)", "ch(x)", "1 + 2", "sqrt(x, key=1)", "x" * 1001,
])
def test_formula_rejects_unsafe_or_invalid(bad):
    with pytest.raises(FormulaError):
        compile_formula(bad)


def test_formula_missing_input():
    with pytest.raises(FormulaError, match="missing input"):
        compile_formula("a * 2").evaluate({}.get)
