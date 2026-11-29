# Progress

## Current phase: P0 — Foundation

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
- MinIO image: Docker Hub/Quay images are gone (MinIO stopped publishing in 2025) → using `cgr.dev/chainguard/minio`

### Next
- Per-dataset grants table — lands with P1 datasets/runs (nothing to grant on yet)
- `sdk/` (Python SDK) — start in P1 once there are data endpoints; `edge/` in P7
- P1: chunked upload → MinIO → worker → ClickHouse

### Blockers
- Decide long-term object store source: Chainguard MinIO (latest-only free tier), build MinIO from source, or an S3-compatible alternative (needs your OK — stack change)
- Dev stack is HTTP; TLS + Keycloak prod mode scheduled for P11
