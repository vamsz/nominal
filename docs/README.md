# REDline documentation

REDline is a self-hosted test and telemetry data platform for hardware teams: UAS, rocket motors, ground and maritime
autonomy, and weapons test ranges. It runs on a single server or a laptop with no external network access.

These pages explain how to get from a test to a defensible result: data in, checked against limits, reviewed, signed
off, and shared under control.

## Start here

| If you want to | Read |
|---|---|
| Install REDline and see your first plot | [Getting started](guides/getting-started.md) |
| Understand the words used in the product | [Glossary](reference/glossary.md) |
| Know what file types REDline reads | [File formats](reference/file-formats.md) |
| Run a test campaign end to end | [Test campaign workflow](guides/test/campaign-workflow.md) |

## Guides

Practical, task-based guides. Each one states who it is for, what you need, and the steps.

**Data**
- [Import data](guides/data/import-data.md): upload files, the import queue, CSV Mapping Wizard, CAN with a DBC
- [Explore a run](guides/data/explore-runs.md): stacked plots, shared cursor, zoom, compare two runs, events
- [Workbooks and formulas](guides/data/workbooks-formulas.md): saved views and derived channels
- [Assets and fleet](guides/data/assets-fleet.md): vehicles, serial numbers, fleet trends

**Test**
- [Test campaign workflow](guides/test/campaign-workflow.md): requirements to signed-off test points
- [Limits and checks](guides/test/limits-checks.md): writing limits that mean what you intend
- [Static fire](guides/test/static-fire.md): thrust and chamber pressure analysis, motor-to-motor compare
- [Procedures, test cards and FRACAS](guides/test/procedures-cards-fracas.md)
- [Requirements verification](guides/test/verification.md): verification matrix and report

**Live and edge**
- [Connect a source](guides/live/connect-sources.md): QGroundControl, Mission Planner, OpenCPN, AIS, scripts
- [Live operations](guides/live/live-ops.md): live plots and live redline alerts during a test
- [Edge agent](guides/live/edge-agent.md): offline capture at the range, resumable sync

**Domain applications**
- [Avionics buses](guides/domain/avionics.md): IRIG 106 Chapter 10, MIL-STD-1553, ARINC 429, ICD import
- [Video sync](guides/domain/video-sync.md): range and onboard video on the data timeline, STANAG 4609 KLV
- [Autonomy data](guides/domain/autonomy.md): label segments, curate datasets, export with lineage
- [Maritime](guides/domain/maritime.md): vessels, sea trials, CTD, sonar, NMEA 2000

**Collaboration**
- [Share Portal](guides/collaboration/share-portal.md): controlled sharing with government and vendors
- [Program Tracker](guides/collaboration/program-tracker.md): milestones, campaign progress, risks
- [AI Analyst](guides/collaboration/analyst-ai.md): ask questions about test data in plain language

**Administration and deployment**
- [Users, roles and access](guides/admin/users-access.md)
- [Audit and compliance](guides/admin/audit-compliance.md)
- [Install and operate](guides/admin/install-operate.md): single server, air-gapped bundle, Kubernetes, backup
- [Performance](guides/admin/performance.md): measured ingest and query numbers, sizing

## Reference

- [Glossary](reference/glossary.md)
- [File formats](reference/file-formats.md)
- [API](reference/api.md)

## Architecture

- [System overview](architecture/overview.md): services, data flow, the import pipeline
- [Architecture review, December 2026](architecture/review-2026-12.md): findings, risks and the remediation plan
