# Procedures, test cards, FRACAS, calibration and HIL benches

The operational records around a test: how it is executed, how it is briefed and flown, how failures are driven to
closure, which instruments were in calibration, and which bench it ran on.

**For:** Test Engineers, test conductors, and quality engineers.

## Procedures

A procedure is an ordered list of steps (for example a static fire countdown or an engine run-up). Executing it
against a run stamps each step's start, end and result onto the run's own timeline, so steps appear as bands on every
plot and as `STEP` events you can jump to.

1. **Programs → (program) → Procedures → New procedure**: name and steps.
2. Open a run (or a live feed) and **Start** the procedure.
3. For each step: **Start step**, then mark it pass or fail with a note.
4. **Complete** the execution, or **Abort** it with a reason.

**Times.** On a live feed, step times come from the server clock. On a recorded run, you mark the time yourself, for
example from the plot cursor, so a log can be annotated after the test.

Failed steps are listed in the run summary next to failed checks.

## Flight test cards

A test card is the briefing and execution record for one sortie: card number, title, asset, test plan, pilot,
conductor, weather limits, abort criteria and a preflight checklist.

Its status moves strictly forward:

```
draft ─► briefed ─► active ─► debriefed ─► closed
```

- **Re-sync** pulls the latest check results of the linked run into the card.
- **Print card** produces a printable kneeboard version.

## FRACAS

Failure Reporting, Analysis and Corrective Action System. A FRACAS report tracks one failure from occurrence to
verified fix, linked to the failure run and time window, the asset, the test point and the finding.

```
open ─► root_cause ─► corrective_action ─► retest ─► closed
                              │              │
                              └──► closed     └──► corrective_action (retest failed)
```

Severity is critical, major or minor. **Report HTML** produces the FRACAS report with the evidence links. Closing
after `retest` should reference the retest run that demonstrates the fix.

## Calibration

**Programs → (program) → Calibration → Add cert** records a calibration certificate: sensor, serial number,
certificate number, lab, stated uncertainty, calibration date, expiry, and a **channel pattern** naming the channels
the sensor produces. A cert can apply to one asset or the whole org.

For each run, REDline reports which channels were covered by an active certificate at the time of the test, which
certificates had expired or been revoked, and which channels had no certificate. Use it before signing off a test
point whose limits depend on instrument accuracy. **Revoke** a certificate when an instrument is found out of
tolerance; runs that depended on it then show it as revoked.

## HIL benches

Register hardware-in-the-loop benches (location, hardware stack, ICD summary, status available / maintenance /
offline), and **Book slot** for a test with firmware version and setup notes. Link the booking to the HIL run and to
a flight run, then **Compare HIL vs flight** to overlay the two and see where the simulation and reality diverge.
