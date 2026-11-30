# Static fire

Analyze a motor firing: thrust and chamber pressure, derived performance metrics, oscillation, and motor-to-motor
comparison, with a standard report.

**For:** propulsion test engineers.

## Import a firing

Import the load cell log and, if separate, the chamber pressure log, like any other file. REDline reads high-rate
CSV (use the [Mapping Wizard](../data/import-data.md#lab-csvs-the-mapping-wizard) for DAQ exports) and RASP `.eng`
thrust curves.

A run gets a **Static fire** tab when REDline finds a thrust channel: a name containing *thrust*, *load*, *force* or
*lc*, in N, kN, lbf or kgf. Units are converted to newtons. Pick a different channel if the guess is wrong.

## Metrics

| Metric | Definition |
|---|---|
| Baseline | Mean of the pre-fire signal. Thrust is tared to it. |
| Ignition, burnout | First and last crossing of the threshold (default 5 % of peak thrust) around the main burn |
| Burn (action) time | Burnout minus ignition |
| Total impulse | Integral of the positive thrust curve, N·s |
| Average thrust | Total impulse / burn time |
| Peak thrust, time to peak | Maximum tared thrust, and its time after ignition |
| Specific impulse | Total impulse / (propellant mass × g0), when the propellant mass is given |
| Motor class | Impulse letter (A = up to 2.5 N·s, each next letter doubles) with average thrust, NAR/TRA style |

Change the threshold for motors with long tails or slow ignition. Enter the propellant mass to get Isp.

## Chamber pressure

Pick a pressure channel from the same run, or from a **separate pressure run** when the pressure logger was its own
DAQ. Separate loggers rarely share a clock, so REDline aligns the pressure log to the thrust log by each one's
ignition rise, then reports peak and average chamber pressure over the burn.

## Oscillation and ringing

REDline computes a power spectral density of the thrust during the burn and reports the dominant frequencies and the
oscillation RMS above 2 Hz (below that is the thrust curve's own shape). The check **Ringing below 5 % of average
thrust** flags combustion instability or a test stand resonance. Treat a failure as a reason to look at the stand
before blaming the motor.

## Compare motors

In a run's **Static fire** tab, add other firings from the same program to compare: thrust curves overlaid from
ignition, with a table of the metrics side by side. Use it for batch acceptance (every motor from a lot against the qualification motor) and
for design changes (grain geometry, propellant formulation).

## Report

**Static fire report** produces an HTML report: run, thrust channel, threshold, metrics table, thrust and pressure
curves, and the spectrum. Print it to PDF.

## Tips

- Log at least 1 kHz for thrust; 10 kHz or more if you care about ringing.
- Record a few seconds of baseline before ignition. Taring depends on it.
- Put limits on derived channels for acceptance: for example a formula `F = MotorStatus.Thrust` with a `range` limit,
  or `duration` limits on chamber pressure above the case rating.
