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

### Next
- Perf: verify with a real 1 GB ULog (extrapolated 1.6 min, budget 2)
- Chunked resumable upload (needed for multi-GB files + edge sync)
- Assets (vehicles/serials), run metadata + tags, search
- Run A vs B overlay
- Per-dataset grants
- Custom Keycloak login theme (glass/black)

### Blockers
- Decide long-term object store source: Chainguard MinIO (latest-only free tier), build MinIO from source, or an S3-compatible alternative (needs your OK — stack change)
- Dev stack is HTTP; TLS + Keycloak prod mode scheduled for P11
