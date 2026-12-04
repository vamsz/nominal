# REDline

Sovereign, air-gapped test & telemetry data platform for defense hardware teams.

**Documentation:** [docs/README.md](docs/README.md): getting started, guides for every application, glossary,
file formats, API reference, and the [architecture review](docs/architecture/review-2026-12.md).

## Layout
- `api/` — FastAPI + SQLAlchemy + Alembic (Python 3.12)
- `web/` — React + TypeScript + Vite (glass UI)
- `deploy/` — Docker Compose: Postgres, Keycloak, ClickHouse, MinIO, Redis, api, web

## Run the full stack
```sh
cp deploy/.env.example deploy/.env    # edit secrets
docker compose -f deploy/docker-compose.yml up --build
```
Smoke test (stack running): `api/.venv/Scripts/python deploy/smoke.py`


Real flight logs to upload: `testdata/real/` (genuine PX4 logs, SHA-256 pinned; `python testdata/fetch_real.py` re-verifies).
Formats: CSV (wide, or long `channel,timestamp,value`), PX4 `.ulg`, ArduPilot DataFlash `.bin`, MAVLink `.tlog`, CAN candump `.log` / Vector `.blf` + `.dbc`

## Where everything runs
| What | URL | Login |
|---|---|---|
| REDline app | http://localhost:3000 (TLS: https://localhost:3443, self-signed) | Keycloak users below |
| System status (live connections) | app → **System** (org admin) | — |
| API docs (OpenAPI) | http://localhost:3000/api/docs | bearer token |
| Keycloak admin | http://localhost:8080/admin | `admin` / `KEYCLOAK_ADMIN_PASSWORD` |
| MinIO console | http://localhost:9001 | `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` |
| Postgres, ClickHouse, Redis | internal Docker network only | `.env` |

Demo users (dev realm only): `admin/demo-admin`, `lead/demo-lead`, `engineer/demo-engineer`, `analyst/demo-analyst`

## Dev loop
```sh
# API (sqlite in-memory for tests; CI runs them on Postgres)
cd api && python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
.venv/Scripts/pytest -q && .venv/Scripts/ruff check .

# Web (proxies /api → localhost:8000)
cd web && npm install && npm run dev
```

## API
OpenAPI docs at `/api/docs` once running. All endpoints need a Keycloak bearer token except `/health*`.
| Method | Path | Who |
|---|---|---|
| GET | `/me` | any signed-in |
| GET/POST | `/programs` | list: members (admin: all) · create: org_admin, program_lead |
| GET | `/programs/{id}` | members, org_admin |
| GET/POST | `/programs/{id}/members` | add: program_lead of program, org_admin |
| DELETE | `/programs/{id}/members/{user_id}` | same |
| GET | `/audit`, `/audit/export.csv` | org_admin |

Org = Keycloak group `/orgs/<slug>`; role = Keycloak realm role. Every query scoped by org.

## Python SDK
`pip install ./sdk`, then `redline.Client.login()` (device login in your browser). See `sdk/README.md`.

## AI Analyst (local, air-gapped)
Runs against any OpenAI-compatible model server on your network (default: Ollama on the host,
`LLM_URL=http://host.docker.internal:11434/v1`, `LLM_MODEL=qwen3:8b`). Start it with `ollama serve` and `ollama pull qwen3:8b`.
The model only sees what the asking user can see; every question is in the audit log.

## Real test data
`testdata/real/`: genuine PX4 flight logs (see its README). Upload them in the app to try every feature on real data.

## Tests
- API (unit + integration, real PX4 logs): `cd api && .venv/Scripts/pytest -q`
- Browser end-to-end (stack running): `cd web && npx playwright test` (set `E2E_USER/E2E_PASS` to use another account)
- Full-stack smoke: `api/.venv/Scripts/python deploy/smoke.py`

## Connecting other systems
Program → **Connections**: API keys for rigs/CI/scripts, signed webhooks (Slack, Jira, n8n), PX4 Flight Review and
URL imports. Receivers verify `X-Redline-Signature: sha256=HMAC(secret, body)`.

## Live feeds
**Live** page → Start a live feed:
- MAVLink: forward telemetry to `udp://<server>:14550-14559` (QGC forwarding, `mavproxy --out=udp:<server>:14550`)
- Telegraf / scripts: `POST /api/live/<feed>/write` with InfluxDB line protocol and a program API key
- Python: `with client.live_stream(feed_id) as s: s.enqueue("engine.rpm", time.time_ns(), 7200.0)`
- ADS-B (OpenSky) and replay of any recorded run
Open test-point limits fire live redline alerts (+ `live.redline` webhooks). Stop & save → normal run.
