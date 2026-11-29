"""Derived-channel formulas: a small, safe expression language over channels (no eval).

    power            = battery_status.voltage_v * Battery.Current
    thrust_smooth    = rolling_mean(MotorStatus.Thrust, 0.1)
    total_impulse    = integral(MotorStatus.Thrust)
    odd_name         = ch("Pitot [raw]") * 0.5

Inputs are aligned to the timeline of the first channel referenced (others linearly interpolated).
"""

import ast
from collections.abc import Callable

import numpy as np

MAX_LEN, MAX_NODES = 1000, 200


def _rolling_mean(t, x, w):
    dt = float(np.median(np.diff(t))) / 1e9 if len(t) > 1 else 1.0
    n = max(1, round(float(w) / dt)) if dt > 0 else 1
    c = np.cumsum(np.insert(x, 0, 0.0))
    out = np.empty_like(x)
    k = min(n, len(x))
    out[:k] = c[1:k + 1] / np.arange(1, k + 1)
    out[k:] = (c[k + 1:] - c[1:len(x) - k + 1]) / n
    # ponytail: window in samples from median dt — assumes near-uniform sampling; resample first if logs are bursty.
    return out


def _integral(t, x):
    ts = (t - t[0]) / 1e9
    return np.concatenate([[0.0], np.cumsum(np.diff(ts) * (x[1:] + x[:-1]) / 2)])


def _derivative(t, x):
    return np.gradient(x, (t - t[0]) / 1e9) if len(x) > 1 else np.zeros_like(x)


ELEMENTWISE = {
    "abs": np.abs, "sqrt": np.sqrt, "exp": np.exp, "log": np.log, "log10": np.log10, "sin": np.sin, "cos": np.cos,
    "tan": np.tan, "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan, "atan2": np.arctan2,
    "min": np.minimum, "max": np.maximum, "clip": np.clip,
}
TIMED = {"rolling_mean": _rolling_mean, "integral": _integral, "derivative": _derivative}  # need the timeline
CONSTS = {"pi": np.pi, "e": np.e}
BINOPS = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide, ast.Pow: np.power,
          ast.Mod: np.mod}


class FormulaError(ValueError):
    pass


def _dotted(node) -> str | None:
    """`a.b.c` (Attribute chain over a Name) → "a.b.c"."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([node.id, *reversed(parts)])
    return None


class Compiled:
    def __init__(self, expr: str):
        if len(expr) > MAX_LEN:
            raise FormulaError(f"formula longer than {MAX_LEN} chars")
        try:
            self.tree = ast.parse(expr.strip(), mode="eval").body
        except SyntaxError as e:
            raise FormulaError(f"syntax error: {e.msg}") from None
        if sum(1 for _ in ast.walk(self.tree)) > MAX_NODES:
            raise FormulaError("formula too complex")
        self.inputs: list[str] = []
        self._check(self.tree)
        if not self.inputs:
            raise FormulaError("formula must reference at least one channel")

    def _ref(self, name: str):
        if name not in self.inputs:
            self.inputs.append(name)

    def _check(self, n):
        if isinstance(n, ast.Constant):
            if not isinstance(n.value, int | float) or isinstance(n.value, bool):
                raise FormulaError("only numeric constants are allowed")
        elif isinstance(n, ast.BinOp):
            if type(n.op) not in BINOPS:
                raise FormulaError(f"operator {type(n.op).__name__} not allowed")
            self._check(n.left)
            self._check(n.right)
        elif isinstance(n, ast.UnaryOp):
            if not isinstance(n.op, ast.USub | ast.UAdd):
                raise FormulaError("only unary + and - are allowed")
            self._check(n.operand)
        elif isinstance(n, ast.Name):
            if n.id not in CONSTS:
                self._ref(n.id)
        elif isinstance(n, ast.Attribute):
            name = _dotted(n)
            if name is None:
                raise FormulaError("invalid channel reference")
            self._ref(name)
        elif isinstance(n, ast.Call):
            fn = n.func.id if isinstance(n.func, ast.Name) else None
            if n.keywords:
                raise FormulaError("keyword arguments are not supported")
            if fn == "ch":
                if len(n.args) != 1 or not isinstance(n.args[0], ast.Constant) or not isinstance(n.args[0].value, str):
                    raise FormulaError('ch() takes one quoted channel name, e.g. ch("Pitot [raw]")')
                self._ref(n.args[0].value)
                return
            if fn not in ELEMENTWISE and fn not in TIMED:
                allowed = ", ".join(sorted({**ELEMENTWISE, **TIMED}))
                raise FormulaError(f"unknown function {fn!r}; allowed: ch, {allowed}")
            for a in n.args:
                self._check(a)
        else:
            raise FormulaError(f"{type(n).__name__} not allowed in formulas")

    def evaluate(self, get: Callable[[str], tuple[np.ndarray, np.ndarray] | None]) -> tuple[np.ndarray, np.ndarray]:
        """get(name) → (t_ns, v) or None. Returns (t_ns, v) on the first input's timeline."""
        data = {}
        for name in self.inputs:
            d = get(name)
            if d is None or not len(d[0]):
                raise FormulaError(f"missing input channel {name!r}")
            data[name] = d
        base_t = data[self.inputs[0]][0]
        aligned = {k: v if t is base_t or np.array_equal(t, base_t) else np.interp(base_t, t, v)
                   for k, (t, v) in data.items()}
        with np.errstate(all="ignore"):
            out = self._eval(self.tree, aligned, base_t)
        return base_t, np.broadcast_to(np.asarray(out, dtype=np.float64), base_t.shape).copy()

    def _eval(self, n, env, t):
        if isinstance(n, ast.Constant):
            return float(n.value)
        if isinstance(n, ast.BinOp):
            return BINOPS[type(n.op)](self._eval(n.left, env, t), self._eval(n.right, env, t))
        if isinstance(n, ast.UnaryOp):
            v = self._eval(n.operand, env, t)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.Name):
            return CONSTS[n.id] if n.id in CONSTS else env[n.id]
        if isinstance(n, ast.Attribute):
            return env[_dotted(n)]
        fn = n.func.id
        if fn == "ch":
            return env[n.args[0].value]
        args = [self._eval(a, env, t) for a in n.args]
        if fn in TIMED:
            x = np.broadcast_to(np.asarray(args[0], dtype=np.float64), t.shape)
            return TIMED[fn](t, x, *args[1:])
        return ELEMENTWISE[fn](*args)


def compile_formula(expr: str) -> Compiled:
    return Compiled(expr)
