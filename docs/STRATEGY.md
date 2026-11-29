# REDline strategy

Nominal is advanced because **everything is linked, it runs automatically, and AI sits on top**, not because it draws better plots.

## The 4 levels
| Level | What | Status |
|---|---|---|
| 1. Viewer | open a file, plot it | ✅ |
| 2. Data platform | upload, store, search, compare, checks | 🟡 most done; rule checks = P2 |
| 3. Workflow platform | test plans, procedures, live ops, reports | ⬜ |
| 4. Intelligence platform | AI agents, fleet learning, prediction | ⬜ (fleet trends started) |

Most competitors stop at Level 2. **Levels 3–4 are where the money is.**

## 10 things that make it Nominal-level
1. **Connected data model**: requirement → test plan → test point → run → channel → finding → report; click any number and see where it came from (FKs + lineage table, day 1)
2. **Workbooks**: saved analysis (plots, math, checks) as a JSON template; re-runs automatically on new runs
3. **Derived channels**: formula engine (`power = voltage * current`, `rolling_mean(thrust, 0.1s)`), compiled to ClickHouse SQL, cached
4. **Procedures**: guided test execution; a step state machine, each step linked to a time window in the data
5. **Live ops**: NATS → stream limit checks → WebSocket, < 300 ms
6. **Real vs sim**: import sim output as a run of type `sim`, overlay + diff, PSD
7. **AI Analyst**: an LLM with tool calling on our API (`query_channel`, `run_check`, `compute_psd`, `create_workbook`) + RAG over test plans/specs; a local LLM (vLLM, open weights) for air-gapped use
8. **Fleet analytics**: per-run summary stats per channel → trends per asset, outlier detection
9. **Connectors + SDK**: Python SDK → LabVIEW connector → open-source parser library
10. **Platform for apps**: public API + webhooks + plugins

## Beyond Nominal (our edge)
- Predictive maintenance ("motor 3 fails in ~20 flights")
- Requirements import: DRDO spec PDF → AI drafts test plan + limits
- Smart edge box (Jetson) running checks offline at the range
- One-click reports in DRDO/CEMILAC format
- AI in Hindi/Telugu for field crews
- Protocols Nominal doesn't list: MIL-STD-1553, ARINC 429, IRIG 106 Ch10, MAVLink, STANAG 4609

## Build order (advanced)
1. Connected data model
2. Derived channels + workbook templates
3. Fleet analytics
4. AI Analyst (tool calling + RAG)
5. Procedures + live ops
6. Sim vs real
7. Predictive ML + requirements import

## Shared core + 3 verticals
Core (build once): ingest + catalog, synced timeline (telemetry/video/logs), auto rule checks, run/vehicle compare,
investigations (findings), reports linked to source, access control + audit, cloud/on-prem/air-gapped.

- **Defense** (first): Range Test, Static Fire, Autonomy Data, Vendor↔Govt Share Portal, Program Tracker, low-bandwidth edge sync.
  Buyers: DRDO labs, ideaForge, drone startups, iDEX winners.
- **Space** (second): ground test (TVAC/vibe/EMI), CesiumJS orbit viewer (TLE/OEM, SGP4), pass tracker, fleet health,
  pre-launch vs on-orbit, anomaly reports. CCSDS, XTCE. Buyers: Pixxel, Digantara, Dhruva, Skyroot, Agnikul.
- **Maritime** (third): sea trial auto-report < 5 min after surfacing, vessel record, nav drift (GPS vs INS/DVL), sonar viewer,
  weather overlay. NMEA 0183/2000, AIS, XTF, ROS2. Buyers: Navy iDEX UUV, Sagar Defence, GRSE, Cochin Shipyard.

**Rule:** sign 1 paying user per vertical before building its full app set.

**The moat isn't features:** linked data model, trust (air-gapped, audited, never loses data), and habit (used every test day).
