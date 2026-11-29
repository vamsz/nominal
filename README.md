# Pariksha

Sovereign, air-gapped test & telemetry data platform for defense hardware teams.

## Layout
- `api/` — FastAPI + SQLAlchemy + Alembic (Python 3.12)
- `web/` — React + TypeScript + Vite (glass UI)
- `deploy/` — Docker Compose: Postgres, Keycloak, ClickHouse, MinIO, Redis, api, web

## Run the full stack
```sh
cp deploy/.env.example deploy/.env    # edit secrets
docker compose -f deploy/docker-compose.yml up --build
```
- App: http://localhost:3000
- Keycloak admin: http://localhost:8080 (admin / `KEYCLOAK_ADMIN_PASSWORD`)
- Smoke test (stack running): `python deploy/smoke.py`
- Demo users (dev realm only): `admin/demo-admin`, `lead/demo-lead`, `engineer/demo-engineer`, `analyst/demo-analyst`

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
