# REDline roadmap: apps, design rules, import

Every item ships as a vertical slice (API + UI + tests on **real recordings only**) and is ticked here when done.
Status of the original phases lives in `PROGRESS.md`.

## Defense apps
- [x] **Range Test**: test points, limits, auto pass/fail on ingest, live redlines, closure sign-off, findings, report
- [x] **Procedures**: step-by-step execution stamped onto the run timeline (live + recorded)
- [x] **Live Ops**: MAVLink UDP, HTTP push / Telegraf, ADS-B, replay; AI watch; operations map
- [x] **Static Fire**: pressure transducer + thrust curves, redlines, impulse / burn time, PSD ringing, motor-to-motor
- [x] **GSQR Trial Tracker / Requirement Verification Matrix**: GSQR/QR parameter → test → result → evidence
- [x] **Flight Test Cards**: printable / tablet cards per sortie (points, limits, abort criteria) linked to data
- [x] **Mission Replay**: 3D path (camera follows) + sensor line of sight + video + plots on one scrubbable timeline
- [x] **FRACAS**: failure → root cause → fix → retest → close, linked to data
- [x] **Config Tracker**: hardware / firmware / parameters per run, in-flight changes, diff vs any run or the previous run on the vehicle
- [x] **Calibration Manager**: certificates + expiry; blocks tests on expired sensors
- [x] **HIL Bench Manager**: bench bookings, setups, HIL results
- [x] **Autonomy Data**: label segments, curate, export training datasets with lineage
- [x] **Vendor ↔ Govt Share Portal**: scoped grants (channels, time window), expiry, revoke, watermark, audit
- [x] **Program Tracker**: milestones (gated on test plans), 5×5 risks, test progress per program from real check results
- [x] **Low-bandwidth Sync**: Rust edge agent (folder watch + MAVLink UDP → tlog), store-and-forward, resumable SHA-256 chunks, bandwidth cap, Ed25519-signed device identity
- Protocols: [x] MAVLink · [x] MIL-STD-1553 · [x] ARINC 429 · [x] IRIG 106 Ch10 (+ ICD import) · [x] STANAG 4609 video (MISB 0601 KLV, footprint, remux)
- [x] **Video Sync**: GoPro MP4 (GPMF GPS/IMU) is its own synced video; range/onboard videos attached with offset

## Maritime apps
- [x] **NMEA 0183 + AIS** ingest (files + live UDP), live AIS traffic on the operations map
- [x] **Sea Trial**: vehicle surfaces → auto-upload → validation report < 5 min
- [x] **Vessel Record**: per-vessel config, hours, faults, maintenance
- [x] **Nav Drift Analyzer**: GPS vs INS/DVL drift
- [x] **Dive Profile Analyzer**: depth, pitch, roll, buoyancy per dive
- [x] **Acoustic Signature**: noise PSD / frequency analysis
- [x] **Endurance & Battery**: energy per km, range prediction, battery health
- [x] **Comms Link Quality**: acoustic modem / RF link vs distance and depth
- [x] **Mission Map Replay**: planned vs actual path with AIS overlay
- [x] **Vibration & Hull Health**: structural vibration trends
- [x] **Maintenance Scheduler**: running hours + next-failure prediction
- [x] **Weather Overlay**: sea state / current vs vehicle performance
- [x] **Sonar Viewer** (XTF) · [x] **CTD** (Sea-Bird .cnv) · [x] **NMEA 2000** · [x] **ROS 2 bags** (.mcap / .db3, any message type incl. custom)
- [x] **Certification Reports**: compliance PDFs linked to raw data (SHA-256)

## Design rules (every screen)
- Dark by default (control rooms, ranges in glare); light mode for reports / print
- Dense, not pretty: data over decoration
- Three status colours only: green pass, red fail, amber pending; everything else grey; always icon + label
- One time cursor shared by plots, map, video and events · charts in Nominal's time-series style (rows on one axis, legend column, event badges)
- Keyboard: `Space` play, `←/→` step, `Z` reset zoom, `/` search, `C` compare
- [x] Classification banner on top (configurable: e.g. RESTRICTED) · [x] top bar · [x] shortcuts (/, ?, Z, ←/→, C)
- Shell: banner · top bar (program switcher, search, user) · app sidebar (Home, Import, Explore, Live, Range,
  Static, Sea, Autonomy, Programs, Share, Admin) — only apps that exist are shown

## Connect (live sources)
- [x] **Connect hub**: auto-discovery of anything sending MAVLink (UDP 14550–14559) or NMEA/AIS (10110–10119) — vehicle /
  autopilot identified from its own heartbeat — one click records it; app catalog (QGroundControl, Mission Planner,
  MAVProxy, PX4/ArduPilot SITL, OpenCPN, Signal K, AIS, ADS-B, Digitraffic, Python/LabVIEW/Telegraf, edge agent) with
  the one setting each needs and auto-record when the first packet lands

## Import (how data gets in)
Done: drag & drop of files / folders, format from first bytes, asset from hardware ID, queue with outcomes.
Done: Mapping Wizard + lab templates (transposed / headerless / ';' / local-clock exports, calibration scale).
Done: edge-agent folder scan. Next: asset QR, USB auto-detect.

Ways in: drag & drop (files / folders) · edge agent folder scan · USB/SD auto-detect · live streams (MAVLink UDP,
NMEA) · API / Python SDK · connectors (PX4 Flight Review, URL; LabVIEW / MATLAB via push).

Pipeline on every file: ① checksum (duplicates skipped) → ② format from first bytes (ULog `ULog`, tlog
`0xFE/0xFD`, Ch10 sync `0xEB25`, NMEA `$`/`!`, CSV header) → ③ asset from serial / UUID in the file → ④ time
(GPS → real clock) → ⑤ parse → channels + units → ⑥ checks + workbook templates → ⑦ notify ("Run 413 ready ·
1 check failed").

Unknown CSV → **Mapping Wizard** (time column + format, asset, column → name + unit, save as lab template).
Asset QR labels: scan to link a run to the right vehicle / vessel.

## Hardening (P11) & AI Hardening (P12)
- [x] Helm chart (app tier; HA data stores via operators) · [x] offline install bundle · [x] backup + monthly restore drill
- [x] load test vs budgets · [x] bounded-memory streaming ingest (`deploy/bench_1gb.py`, real CSV repeated to 1 GB) · [x] real 1 GB ULog run (4 real logs, 1,249 MB in 85.1 s, `deploy/bench_ulog.py`) · [x] OWASP ASVS L2/L3 review + automated pen-test suite (`docs/security-review.md`) · [x] P12 Analyst AI hardening (persistent sessions, air-gapped BM25 RAG, prompt-injection defense, grounding verifier) · [ ] external CERT-In pen test
