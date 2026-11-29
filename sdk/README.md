# REDline Python SDK

Everything the UI does, from Python. Standard library only, so it installs on air-gapped lab machines.

```sh
pip install ./sdk
```

```python
import redline

rl = redline.Client.login()            # prints a URL; approve in your browser (OAuth device flow)
# or: redline.Client(token="<access token>")

p = rl.create_program("HX-2 Static Fire")
run = rl.upload(p["id"], "fire-03.blf", dbc="hx2.dbc")      # waits for parse + checks
print([c["name"] for c in run["channels"]])

d = rl.data(run["id"], ["MotorStatus.Thrust"], t0=0.5, t1=5)  # min/max downsampled
rl.create_formula(p["id"], "impulse", "integral(MotorStatus.Thrust)", unit="N·s")

plan = rl.create_test_plan(p["id"], "Qualification")
rl.add_test_point(plan["id"], "TP-01", "Nominal burn",
                  limits=[{"channel": "MotorStatus.ChamberPressure", "kind": "max", "hi": 50}])
print(rl.checks(run["id"]))
rl.report(plan["id"], "qual-report.html")

print(rl.ask("Did chamber pressure exceed 50 bar in any run?", program_id=p["id"]))
```

Limit kinds: `min` (lo) · `max` (hi) · `range` (lo, hi) · `rate` (hi, units/s) · `duration` (hi, window_s).
Formula functions: `abs sqrt exp log log10 sin cos tan asin acos atan atan2 min max clip rolling_mean(x, s)
derivative(x) integral(x) ch("odd name")`.
