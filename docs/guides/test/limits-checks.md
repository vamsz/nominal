# Limits and checks

Exactly what each limit type computes, so a limit means what you intend.

**For:** Program Leads writing test points, and anyone reviewing a verdict.

## Principles

- **Every sample.** Limits are evaluated on every stored sample of the channel, never on the downsampled data the
  plots show.
- **Non-finite values are skipped.** NaN and infinite samples are dropped at import and never reach a check.
- **Automatic.** Checks run after every import and recompute when limits or formulas change.
- **One channel per limit.** To check a combination (power, a ratio, a difference), define a
  [formula](../data/workbooks-formulas.md) and put the limit on the derived channel.

## Limit types

| Type | Fields | Passes when | Reported value |
|---|---|---|---|
| `min` | `lo` | every sample ≥ `lo` | the minimum |
| `max` | `hi` | every sample ≤ `hi` | the maximum |
| `range` | `lo`, `hi` | every sample within `lo`..`hi` | the worse of min and max |
| `rate` | `hi` (per second) | \|Δvalue / Δtime\| between consecutive samples ≤ `hi` | the largest slope |
| `duration` | `hi`, `window_s` | the longest continuous stretch above `hi` lasts ≤ `window_s` seconds | the longest stretch, in s |

For a failed limit REDline also records the **first violation window**: from the first failing sample to the last
consecutive failing sample. For `duration`, it is the longest stretch.

## Verdicts

A test point's verdict on a run combines its limits:

| Verdict | When |
|---|---|
| pass | every limit passed |
| fail | at least one limit failed |
| partial | none failed, but at least one limit had no data |
| no data | no limit could be evaluated: the run lacks the channels |

Only **pass** allows closure.

## Writing good limits

- **Use `duration` for thermal and pressure exposure.** "Above 85 °C for more than 2 s" is usually the real
  requirement; a bare `max 85` fails on a single noisy sample.
- **Be careful with `rate` on fast or noisy channels.** The slope is taken between consecutive samples, so noise on a
  10 kHz channel produces large instantaneous slopes. Smooth first with a formula,
  `rolling_mean(channel, 0.01)`, and put the rate limit on the smoothed channel.
- **Mind the sign convention.** PX4 `vehicle_local_position.z` is metres down: a ceiling of 120 m above takeoff is
  `min -120` on `z`, or `max 120` on a formula `alt = -vehicle_local_position.z`.
- **Name units in the test point title.** Limits are stored as numbers in the channel's own unit.

## Known gaps

- `duration` covers "above" only. For "below for too long", define a formula that negates the channel.
- A data dropout inside a stretch is counted as continuous time.
- Limits apply to every run of the program and the whole run (see the
  [campaign workflow](campaign-workflow.md#current-limitation)).

These are tracked in the [architecture review](../../architecture/review-2026-12.md).
