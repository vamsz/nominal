# Test campaign workflow

Run a test campaign from requirements to signed-off test points, with every verdict traceable to the raw file that
produced it.

**For:** Program Leads (plan) and Test Engineers (execute, close, report findings).

## The model

```
Requirement ──verified by──► Test point ──has──► Limits
                                  │                  │
                                  │      evaluated on every sample of each linked run,
                                  │      inside the test point's evaluation window
                                  ▼                  ▼
                           Closure (sign-off) ◄── Verdict per run: pass / fail / partial / no data
                                  │
                       run + SHA-256 of the raw file, recorded in the audit log
```

| Term | Meaning |
|---|---|
| Requirement | A checkable statement the system shall meet. Essential or desirable, with a reference (for example a GSQR paragraph) and a target. |
| Test plan | A named group of test points for one campaign or test event. |
| Test point | One condition to demonstrate, with its limits, the runs it judges (linked runs or every run) and an optional evaluation window. Optionally verifies one requirement. |
| Limit | A rule on one channel: min, max, range, rate of change, or duration. See [Limits and checks](limits-checks.md). |
| Verdict | The result of a test point's limits on one run. |
| Closure | The sign-off that a test point is demonstrated, against a specific passing run. |
| Finding | An issue raised from the data, with severity, comments and a resolution. |

## 1. Enter requirements

**Programs → (program) → Requirements.** Enter each requirement with a code (`QR-4.2.1`), a title, the full text,
its category (essential / desirable), the source reference and the target value.

## 2. Build the test plan

**Programs → (program) → Test plans → Create plan.** Open the plan and **Add test point** for each condition:

- **Code and title**: `TP-07 Hover in 15 kt crosswind`.
- **Conditions**: the setup in words (configuration, weather, mass). This text goes into the report.
- **Requirement**: the requirement this point verifies, if any.
- **Judges**: *linked runs only* (default) or *every run* for a program-wide safety redline.
- **Evaluate only where**: optional window, for example `vehicle_status.nav_state == 3` for the hover phase.
- **Limits**: one or more rules on channels.

A linked test point judges a run once the run is linked to it; a program-wide test point judges every run already
in the program and every future import. See [Limits and checks](limits-checks.md#which-runs-a-test-point-judges).

## 3. Fly or fire, then import

Import the data (see [Import data](../data/import-data.md)) and pick the test points the run executes, or record it
live. Checks run automatically. The plan page shows **Verdicts: test points × runs**: one row per test point, one
column per run, each cell pass / fail / partial / no data, or empty with a **Link** button when the run is not linked
to that test point. *No data* means the run does not contain the channel the limit needs, or the evaluation window
never opened.

When limits or formulas change, **Re-run checks** recomputes every run.

## 4. Investigate failures

Click a failed cell or open the run's **Checks & events** tab. Each failed limit shows the observed value and the first
violation window; clicking it zooms every plot to that window. If it is a real issue, **Raise finding**: the finding
keeps the run, the time window and the limit, and the team discusses it in comments until it is marked resolved.

## 5. Close test points

**Close test point** on a passing run, with a note. REDline refuses closure unless every limit of that test point
passed on that run. The closure records who signed, when, the run, and the SHA-256 of the raw file; it is written to
the audit log and sent to webhooks as `testpoint.closed`. A Program Lead can **Reopen** a closed point; that is
audited too.

## 6. Report

**Test report** produces an HTML report of the plan: test points, conditions, limits, verdicts per run, closure
sign-offs and the checksums of the source files. Print it to PDF from the browser. The
[verification matrix](verification.md) rolls the same evidence up by requirement.

## Upgrading from earlier versions

Test points created before scoped evaluation keep judging **every run** (scope *program-wide*), so no verdict changed
on upgrade. Open each plan and use **Make linked** on test points that describe one test condition, then link their
runs.
