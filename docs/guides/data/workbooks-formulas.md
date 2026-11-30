# Workbooks and formulas

Save the views your team uses, and compute the channels your files do not contain.

**For:** Test Engineers and Analysts. Creating formulas and workbooks needs write access to the program.

## Workbooks

A workbook is a named set of channels saved in a program. Everyone in the program opens the same view on any run
that has those channels, so a test review starts from a shared picture instead of each engineer rebuilding plots.

**Create one from a run.** In the run view, select channels in **Channels**, then **Save view** and give it a name.

**Create one from a question.** The AI Analyst can propose a workbook for what you asked; save it from the answer.

Workbooks are listed under **Programs → (program) → Formulas & workbooks**.

## Formulas (derived channels)

A formula computes a new channel from existing ones. It is defined once per program and applied to every run in the
program, including runs imported before the formula existed. Derived channels are stored like recorded ones, so they
plot, compare and get checked against limits the same way.

Add one under **Programs → (program) → Formulas & workbooks → Add formula**.

### Syntax

```
power         = battery_status.voltage_v * battery_status.current_a
thrust_smooth = rolling_mean(MotorStatus.Thrust, 0.1)
impulse       = integral(MotorStatus.Thrust)
pitot         = ch("Pitot [raw]") * 0.5
```

- Refer to a channel by its exact name. Names containing spaces or brackets go inside `ch("...")`.
- Operators: `+ - * / **`, unary minus, parentheses.
- Functions: `abs sqrt exp log log10 sin cos tan asin acos atan atan2 min max clip`.
- Time functions: `rolling_mean(x, seconds)`, `integral(x)` (trapezoidal, over time in seconds),
  `derivative(x)` (per second).
- Constants: `pi`, `e`.

### How inputs are aligned

The result uses the timeline of the **first channel referenced**. Other channels are linearly interpolated onto it.
Put the fastest or most important channel first.

`rolling_mean` sizes its window from the median sample interval. On bursty logs (irregular sampling), resample first
or expect the window to vary in real time.

### Safety

Formulas are parsed into a restricted expression tree. There is no `eval`, no attribute access, no imports, and limits
on length and size. A formula that fails on a run is reported per run and does not stop the rest of the pipeline.

## Using derived channels in checks

Limits can reference derived channels. Example: a limit of `max 6000 W` on `power` above is evaluated on every
sample of the derived channel after each import.
