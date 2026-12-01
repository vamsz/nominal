# Limits and checks

Exactly what each limit type computes, so a limit means what you intend.

**For:** Program Leads writing test points, and anyone reviewing a verdict.

## Principles

- **Every sample.** Limits are evaluated on every stored sample of the channel, never on the downsampled data the
  plots show.
- **Non-finite values are skipped.** NaN and infinite samples are dropped at import and never reach a check.
- **Automatic.** Checks run after every import and recompute when limits, formulas or links change.
- **Scoped.** A test point judges only the runs it applies to, and only inside its evaluation window (below).
- **One channel per limit.** To check a combination (power, a ratio, a difference), define a
  [formula](../data/workbooks-formulas.md) and put the limit on the derived channel.

## Limit types

| Type | Fields | Passes when | Reported value |
|---|---|---|---|
| `min` | `lo` | every sample ≥ `lo` | the minimum |
| `max` | `hi` | every sample ≤ `hi` | the maximum |
| `range` | `lo`, `hi` | every sample within `lo`..`hi` | the worse of min and max |
| `rate` | `hi` (per second), optional `window_s` | the slope between the means of every pair of adjacent `window_s` windows stays ≤ `hi` | the largest windowed slope |
| `duration` | `window_s`, and `hi` (above), `lo` (below) or both (outside `lo`..`hi`) | the longest continuous stretch beyond the bound lasts ≤ `window_s` seconds; a data gap longer than 5 sample intervals ends a stretch | the longest stretch, in s |

For a failed limit REDline also records the **first violation window**: from the first failing sample to the last
consecutive failing sample. For `duration`, it is the longest stretch. For `rate`, it spans the first run of
violating windows.

### How `rate` is measured

Raw sample-to-sample slope turns sensor noise into enormous rates on fast channels. REDline instead compares the
mean of each window `[t, t+w)` with the mean of the next `[t+w, t+2w)` and divides by the distance between their
centres, for every start sample. `window_s` sets `w`; left blank it is **10 median sample intervals** (100 ms at
100 Hz, 0.2 ms at 50 kHz). Measured on the real Kenworth J1939 engine speed: raw slope 26,487 rpm/s (frame noise),
100 ms windows 2,127 rpm/s, 1 s windows 800 rpm/s. Pick the window that matches the physics you are protecting.

## Which runs a test point judges

| Scope | Judges | Use for |
|---|---|---|
| **Linked runs** (default) | only runs linked to the test point | the conditions of one test: hover, a burn, a sea state |
| **Every run** (program-wide) | every run in the program | true safety redlines that apply always |

Link a run to a test point in any of these ways:

- **At import**: pick the test points the run executes (Import → *Executes test points…*), or pass `test_points`
  with the upload API.
- **From the verdict matrix**: the empty cell shows **Link**; hover a linked cell for **×** to unlink.
- **From a test card**: *Sync checks* links the card's test points to the card's run.
- **For a live session**: pass `test_points` when starting the feed; their redlines alert live.

Links are audited (`testpoint.link_run`, `testpoint.unlink_run`). The closure evidence run cannot be unlinked while
the test point is closed.

## Evaluation window

A test point can restrict its limits to the part of the run where a condition holds: a channel, an operator
(`==`, `!=`, `>`, `>=`, `<`, `<=`) and a value. Examples:

| Window | Meaning |
|---|---|
| `vehicle_status.nav_state == 3` | only while in the hover / position-hold mode |
| `CCVS1.WheelBasedVehicleSpeed > 5` | only while the vehicle is moving |
| `MotorStatus.Thrust > 20` | only during the burn |

The condition channel is held at its last value between its samples. Measured on the real Kenworth drive: engine
speed fails `600..2100 rpm` over the whole run (idle at 568.5 rpm while parked) and passes with the window
`speed > 5` (625–1571 rpm while driving). A window with no samples gives *no data*, not a pass.

## Verdicts

A test point's verdict on a run combines its limits:

| Verdict | When |
|---|---|
| pass | every limit passed |
| fail | at least one limit failed |
| partial | none failed, but at least one limit had no data |
| no data | no limit could be evaluated: the run lacks the channels, or the window has no samples |
| not linked | the test point is scoped to linked runs and this run is not linked (shown as an empty cell) |

Only **pass** allows closure.

## Writing good limits

- **Use `duration` for thermal and pressure exposure.** "Above 85 °C for more than 2 s" is usually the real
  requirement; a bare `max 85` fails on a single noisy sample.
- **Set the `rate` window to the physics.** A chamber pressure rise rate is judged over milliseconds; a battery
  temperature rise over tens of seconds. The default (10 sample intervals) suppresses sample noise only.
- **Scope before you tighten.** If a limit fails on takeoff or landing, give the test point an evaluation window
  rather than widening the limit.
- **Mind the sign convention.** PX4 `vehicle_local_position.z` is metres down: a ceiling of 120 m above takeoff is
  `min -120` on `z`, or `max 120` on a formula `alt = -vehicle_local_position.z`.
- **Name units in the test point title.** Limits are stored as numbers in the channel's own unit.

## Known gaps

- A data dropout inside a stretch is counted as continuous time.
- Live redlines judge each incoming batch; `duration` limits and evaluation windows are applied when the session is
  stopped and saved.

These are tracked in the [architecture review](../../architecture/review-2026-12.md).
