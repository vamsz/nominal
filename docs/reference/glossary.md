# Glossary

Terms used in REDline and in these pages. Product-specific meanings are marked *In REDline*.

**Action time (burn time).** The time a motor produces useful thrust: from the first to the last crossing of a
threshold, by default 5 % of peak thrust. See [Static fire](../guides/test/static-fire.md).

**API key.** *In REDline*, a credential for machines (rigs, CI, scripts) that acts within one program and can be
revoked. Created under Program → Connections.

**ARINC 429.** A one-way avionics data bus. Each 32-bit word carries a label (octal), an SDI, data and an SSM status.
See [Avionics buses](../guides/domain/avionics.md).

**Asset.** *In REDline*, a physical item with an identity: vehicle, motor, sensor, ground station, vessel, UUV, USV
or AUV. Runs link to assets. See [Assets and fleet](../guides/data/assets-fleet.md).

**Audit log.** *In REDline*, the append-only record of every write, sign-in, export, share and AI query, enforced by
the database. See [Audit and compliance](../guides/admin/audit-compliance.md).

**BNR.** Binary encoding in ARINC 429: two's complement with the sign at bit 29, scaled to a full-scale range.

**Channel.** A named quantity with its values over time and a unit, for example `vehicle_attitude.roll_deg`. Also
called a signal, tag or parameter.

**Chapter 10 (IRIG 106 Ch10).** The flight test recorder file format: packets of time, bus traffic, video and
setup (TMATS) data from one recorder.

**Check.** *In REDline*, the evaluation of one limit on one run, inside the test point's evaluation window. Produces
pass, fail or no data, with the observed value and the first violation window.

**Closure.** *In REDline*, the sign-off that a test point is demonstrated, made against a run on which every limit
passed. Records who, when, the run and the raw file's SHA-256.

**Connect.** *In REDline*, the page where applications that send live data are set up and detected. See
[Connect a source](../guides/live/connect-sources.md).

**CTD.** Conductivity, temperature and depth: an oceanographic profile, typically from a Sea-Bird instrument (`.cnv`).

**Dataset.** *In REDline*, a curated, locked set of approved segments with a manifest linking each to its raw file.
See [Autonomy data](../guides/domain/autonomy.md).

**DBC.** A CAN database file that defines how to decode raw CAN frames into signals.

**Derived channel.** A channel computed by a formula from other channels, for example power from voltage and
current. See [Workbooks and formulas](../guides/data/workbooks-formulas.md).

**Downsampling.** Reducing data to fewer points for display. REDline draws min/max envelopes so no spike disappears,
and never uses downsampled data for checks.

**Edge agent.** *In REDline*, the program that captures data at the range and syncs it when a link is available. See
[Edge agent](../guides/live/edge-agent.md).

**Evaluation window.** *In REDline*, the part of a run where a test point's limits apply, given as a channel
condition such as `vehicle_status.nav_state == 3`. See [Limits and checks](../guides/test/limits-checks.md).

**Event.** A point or span of time worth noting: a message the vehicle logged, a procedure step, a redline alert.

**External Viewer.** *In REDline*, a role for people outside the program (government, vendors) who see only what is
explicitly shared with them.

**Finding.** *In REDline*, an issue raised from the data, linked to a run and time window, with severity, comments
and a resolution.

**FRACAS.** Failure Reporting, Analysis and Corrective Action System: tracks a failure from occurrence through root
cause and corrective action to a verified retest.

**GSQR / QR.** General Staff Qualitative Requirements / Qualitative Requirements: the requirement documents of an
Indian defense acquisition, entered in REDline as requirements.

**Grounding.** *In REDline*, the AI Analyst's check of which numbers and IDs in an answer appear in tool results.

**HEARTBEAT.** The MAVLink message every system sends about once a second, identifying its autopilot and vehicle
type. REDline uses it to name detected sources.

**HIL (hardware-in-the-loop).** Testing real flight hardware against a simulation of the vehicle and environment.

**ICD (interface control document).** Defines where each parameter lives on a bus and how to convert it to
engineering units. REDline imports ICDs as CSV.

**Ingest.** *In REDline*, parsing a stored raw file into channels and samples. Idempotent: the same bytes produce
the same run.

**KLV.** Key-length-value encoding of metadata in motion imagery. STANAG 4609 video carries MISB ST 0601 KLV.

**Linked run.** *In REDline*, a run that executes a test point. A test point with scope *linked* judges only its
linked runs; one with scope *program* judges every run.

**Limit.** *In REDline*, a rule on one channel: min, max, range, rate (windowed slope) or duration. See
[Limits and checks](../guides/test/limits-checks.md).

**Live feed.** *In REDline*, a run with status `live` that receives samples as they arrive.

**MAVLink.** The message protocol used by PX4, ArduPilot and most small UAS ground stations.

**MIL-STD-1553.** A command/response avionics bus: a bus controller addresses remote terminals (RT) and their
subaddresses (SA), each message carrying up to 32 data words.

**NED.** North-east-down coordinate frame. PX4 local position `z` is down, so altitude is `-z`.

**NMEA 0183 / 2000.** Marine instrument data standards: 0183 is ASCII sentences (`$GPRMC`, `!AIVDM`); 2000 is a CAN
network.

**Org.** *In REDline*, the top-level tenant. Every query is scoped to the caller's org.

**Program.** *In REDline*, the unit of access and organization: runs, test plans, requirements, members.

**PSD (power spectral density).** How a signal's power spreads across frequency; used for vibration and combustion
oscillation.

**Raw file.** *In REDline*, the original uploaded file. Stored immutably with its SHA-256; the source of truth.

**Redline.** A limit that must never be crossed during a test; in REDline, also the live alert raised when it is.

**Re-parse.** *In REDline*, ingesting a run again from its stored raw file, for example after importing an ICD
(run → Details → Re-parse).

**Requirement.** A checkable statement the system shall meet, verified by test points. See
[Requirements verification](../guides/test/verification.md).

**Ringing.** Oscillation superimposed on a thrust curve, from combustion instability or test stand resonance.

**Run.** *In REDline*, one test execution: one raw file or one live session, with its channels.

**SDI / SSM.** ARINC 429 source/destination identifier, and sign/status matrix (whether the data is valid).

**Segment.** *In REDline*, a labeled time window on a run, used for autonomy datasets.

**Share.** *In REDline*, a scoped, expiring, revocable grant of a run's channels and time window to someone outside
the program. See [Share Portal](../guides/collaboration/share-portal.md).

**Specific impulse (Isp).** Total impulse divided by propellant weight (mass × g0), in seconds.

**STANAG 4609.** NATO standard for motion imagery: video in an MPEG-2 transport stream with KLV metadata.

**Test card.** *In REDline*, the briefing and execution record of one sortie, moving from draft to closed.

**Test plan.** *In REDline*, a named group of test points for a campaign.

**Test point.** *In REDline*, one condition to demonstrate, with its limits, its scope (linked runs or every run),
an optional evaluation window, and optionally the requirement it verifies.

**TMATS.** Telemetry Attributes Transfer Standard: the setup record in a Chapter 10 file describing its channels.

**Total impulse.** The integral of thrust over time, in newton-seconds.

**ULog.** PX4's binary flight log format: every logged uORB topic, parameters and messages.

**Verdict.** *In REDline*, a test point's result on one run: pass, fail, partial or no data.

**Watermark.** *In REDline*, the line at the top of every shared export naming the recipient, their org and the grant.

**Workbook.** *In REDline*, a saved set of channels that the whole program opens as one view.
