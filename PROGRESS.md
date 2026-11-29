# Progress

## Current phase: P1 — Data Core (slice 1 done)

## P0 — Foundation ✅

### Done (2026-11-29)
- Monorepo: `api/`, `web/`, `deploy/`, CI
- API: Keycloak JWT validation (RS256, iss/aud/exp), org from `/orgs/<slug>` group, JIT user/org provisioning
- Orgs, programs, members; RBAC (realm roles) + program membership; deny by default; cross-org → 404
- Audit log: every write + login + export, who/what/when/IP; CSV export; Postgres trigger blocks UPDATE/DELETE/TRUNCATE
- Alembic migration 0001; health `/health`, `/health/ready`
- Docker Compose: Postgres 16, Keycloak 26 (realm import, PKCE client, demo users), ClickHouse, MinIO, Redis, api, web
- Web: OIDC PKCE sign-in, programs, members, audit log; iOS glass theme; fonts vendored
- Tests: 6 pass locally (sqlite) + append-only trigger test on Postgres in CI
- ✅ Verified end-to-end on Docker (`python deploy/smoke.py`): real Keycloak PKCE login → create program → add member → RBAC 403s → audit rows with IP → CSV export; Postgres rejects DELETE on audit_log
- Invite-only accounts (like Nominal): Org Admin → People → Invite; API creates the Keycloak user via service account (org group + role); emails a set-password link if SMTP exists, else one-time temp password + forced change at first login; invitees can be added to programs before first sign-in; audited
- Renamed product to **REDline** (realm `redline`, clients `redline-web`/`redline-api`)
- Black Nominal-style UI with dark glass + red accent; System page: live status of Postgres/Keycloak/ClickHouse/MinIO/Redis + console links
- MinIO image: Docker Hub/Quay images are gone (MinIO stopped publishing in 2025) → using `cgr.dev/chainguard/minio`

## P1 — Data Core

### Done (2026-11-29) — slice 1
- Upload (`POST /programs/{id}/runs`) → SHA-256 → MinIO bucket `raw` (object lock: immutable) → arq job
- Worker (`worker` service): parse → ClickHouse `samples(run_id, channel_id, t DateTime64(9), v)` + channel catalog in Postgres; idempotent (re-parse clears first); failures marked with error, `POST /runs/{id}/reparse`
- Parsers: CSV (time col in s or ISO-8601, units from `name [unit]`), PX4 ULog (pyulog); synthetic test files via `testdata/make_testdata.py`
- Same file twice in a program → same run (dedupe on sha256)
- `GET /runs/{id}/data`: min/max downsampling per time bucket, any zoom
- UI: runs table with live status, run view with channel search, stacked uPlot charts, synced cursor + drag-zoom across all charts
- Access: upload = program lead / test engineer / org admin; external viewers blocked until grants (P5)
- Measured on laptop Docker: 100 MB ULog (13.4M samples) ingested in 8.7 s (packed RowBinary inserts, was 13.4 s) → 1 GB ≈ 1.6 min incl. upload; plot queries 18–69 ms at any zoom
- Parsers: MAVLink .tlog (pymavlink, units from message defs), CAN candump .log / Vector .blf decoded via DBC (cantools + python-can, units from DBC); DBC stored immutably next to the log

### Done (2026-11-29) — v0.2 production pass
- Connected data: assets (vehicle/motor/sensor/spacecraft/vessel + serial), runs linked to assets, tags, notes, per-channel mean
- Fleet trend `GET /fleet/trend`: per-run min/mean/max of a channel across runs (per asset) → Assets & fleet page with chart
- Global search `GET /search` (programs, runs incl. tags, channels, assets; wildcards escaped) → Ctrl+K command palette
- Home dashboard `GET /home`: stats + recent runs across all readable programs
- UX: real URLs (#/runs/<id>, deep links, back button), breadcrumbs, drag-drop upload with progress bar, toasts,
  empty/loading states, run metadata bar (asset, tags, notes), run A vs B overlay (time-aligned), live cursor values
- Ops: JSON access logs + X-Request-ID, CSP + security headers, immutable asset caching, streamed upload proxy
- `deploy/seed_demo.py`: realistic demo workspace through the public API
- Strategy saved in `docs/STRATEGY.md` (4 levels, 10 features, verticals, build order)

### Next (follows docs/STRATEGY.md build order)
1. **P2 Range Test** (closes Level 2): test plans → test points with limits → auto checks on ingest → pass/fail → closure + sign-off → findings → report. This is where the linked data model (requirement → test point → run → finding → report) gets built.
2. Derived channels (formula → ClickHouse SQL) + workbook templates that re-run on new runs
3. Python SDK (API-first: everything the UI does)
4. AI Analyst: local LLM + tool calls on our API (P12, pulled forward per strategy)
5. Platform hardening: chunked resumable upload, per-dataset grants, Keycloak login theme, 1 GB perf verification

### Blockers
- Decide long-term object store source: Chainguard MinIO (latest-only free tier), build MinIO from source, or an S3-compatible alternative (needs your OK — stack change)
- Dev stack is HTTP; TLS + Keycloak prod mode scheduled for P11
