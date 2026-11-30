# Explore a run

Read a run the way you would in the vehicle's own tools, with every signal on one synchronized timeline.

**For:** everyone with access to the program.

## The run view

Open a run from **Programs → (program) → Runs**, from **Import**, or with **Ctrl+K** search. Tabs appear only when the
run has the data for them:

| Tab | Shows | Appears when |
|---|---|---|
| Overview | Key signals stacked as rows on one time axis, plus the vehicle's log messages | Always |
| Replay | The trajectory on a 3D globe (offline imagery), synchronized with the plots | The run has a position track |
| Static fire | Thrust and chamber pressure analysis | A thrust channel is found |
| Maritime | Navigation drift, dives, acoustics, endurance | The run is a vessel or underwater vehicle |
| Motion, Attitude & control, Position, Sensors, Environment, Power & system | Plots grouped the way the source software groups them | Matching channels exist |
| Channels | Every channel: name, unit, samples, min / max / mean | Always |
| Checks & events | Limit results with the violation window, and logged events | Always |
| Config | Hardware, firmware and parameters used; what changed versus another run | The file records them |
| Details | File, checksum, format, size, asset, tags | Always |

## Navigate the timeline

All plots share one cursor and one zoom.

| Action | How |
|---|---|
| Zoom | Drag across any plot |
| Reset zoom | **Z** |
| Pan a quarter window | **←** / **→** |
| Jump to an event | Click it in Logs or Checks & events |
| Open search | **Ctrl+K** or **/** |
| Keyboard help | **?** |

Plots draw min/max envelopes computed on the server, so a one-sample spike is visible at every zoom level. Gaps in the
data are drawn as gaps, never bridged with a line.

## Compare two runs

Press **C** or open **Compare with…** and choose another run. Channels are matched by name and drawn over the current
run on the same relative time axis. Use it for run A versus run B: same maneuver, different firmware; same motor
design, different batch.

## Plot any channel

Open **Channels**, filter by name, and click channels to add them to the plot. With channels selected, **Save view**
stores the selection as a workbook in the program so the team opens the same view. See
[Workbooks and formulas](workbooks-formulas.md).

## Events and checks

**Checks & events** lists each limit with its result. A failed limit shows the first violation window; click it to
zoom the plots to that window. From a failure, **Raise finding** opens a finding linked to the run and time window,
so the discussion stays attached to the evidence.

## What changed between flights

**Config** shows the hardware, firmware build and every parameter recorded in the file, and compares them with the
previous run on the same asset (or any run you choose). Parameter changes made during the flight are listed with
their time. When a behavior changes between two flights, start here.
