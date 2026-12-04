# API

Everything in the UI is available through the REST API. The interactive reference (OpenAPI) is served by every
installation at **`/api/docs`**; the machine-readable schema is at `/api/openapi.json`.

## Authentication

Every endpoint except `/api/health*` needs a bearer token:

```
Authorization: Bearer <token>
```

| Caller | Token |
|---|---|
| A person, from a script | OAuth device flow through Keycloak (`redline.Client.login()` in the SDK) |
| A rig, CI job or service | A program API key (Program → Connections → Create key) |
| An edge device | Not a bearer token: Ed25519-signed requests (see [Edge agent](../guides/live/edge-agent.md)) |

Responses follow the caller's permissions exactly as in the UI: a resource you cannot read returns `404`, an action
your role does not allow returns `403`.

## Python SDK

Standard library only, so it installs on air-gapped machines:

```sh
pip install ./sdk
```

```python
import redline

rl = redline.Client.login()                       # device flow: approve in the browser
p = rl.create_program("HX-2 Static Fire")
run = rl.upload(p["id"], "fire-03.blf", dbc="hx2.dbc")      # waits for parse and checks
d = rl.data(run["id"], ["MotorStatus.Thrust"], t0=0.5, t1=5)  # min/max envelope
rl.create_formula(p["id"], "impulse", "integral(MotorStatus.Thrust)", unit="N·s")
plan = rl.create_test_plan(p["id"], "Qualification")
tp = rl.add_test_point(plan["id"], "TP-01", "Nominal burn",
                       limits=[{"channel": "MotorStatus.ChamberPressure", "kind": "max", "hi": 50}],
                       window={"channel": "MotorStatus.Thrust", "op": ">", "value": 20})  # during the burn
rl.link_run(tp["id"], run["id"])                  # or upload(..., test_points=[tp["id"]])
print(rl.checks(run["id"]))
rl.report(plan["id"], "qual-report.html")
print(rl.ask("Did chamber pressure exceed 50 bar in any run?", program_id=p["id"]))
```

## Main endpoints

Paths are relative to `/api`.

**Programs and people**

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/programs` | List programs you can read; create (Org Admin, Program Lead) |
| GET, POST | `/programs/{id}/members` | Members; add or change (Program Lead, Org Admin) |
| GET | `/me` | The signed-in user, org and roles |
| GET | `/audit`, `/audit/export.csv` | Audit log (Org Admin) |

**Data**

| Method | Path | Purpose |
|---|---|---|
| POST | `/programs/{id}/runs` | Upload a file (multipart `file`, optional `dbc`, `name`, `mapping`, `test_points` as comma-separated ids). `201` new, `200` duplicate |
| POST | `/programs/{id}/uploads` | Start or resume a chunked upload (`filename`, `size`, `chunk_size` 64 KiB–16 MiB, `last_modified`, optional `name`, `test_points`, `mapping`). Returns `upload_id` and the chunks already `received` |
| PUT | `/uploads/{id}/chunks/{n}` | One chunk as the raw body, with `X-Chunk-SHA256`; a mismatch is rejected (`422`) and should be resent |
| POST | `/uploads/{id}/complete` | Assemble and ingest (optional multipart `dbc`). `201` new run, `200` duplicate |
| GET | `/programs/{id}/runs`, `/runs/recent` | List runs |
| GET | `/runs/{id}` | Run with channels, events and file info |
| GET | `/runs/{id}/data?channels=<ids>&t0=&t1=&max_points=` | Min/max envelope per channel (up to 20 channels, 10–20,000 points) |
| POST | `/runs/{id}/reparse` | Ingest again from the stored raw file |
| GET | `/search?q=` | Programs, runs, channels and assets |

**Test**

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/programs/{id}/requirements` | Requirements |
| GET, POST | `/programs/{id}/test-plans` | Test plans |
| POST | `/test-plans/{id}/test-points` | Add a test point with limits, `scope` (`linked` default, or `program`) and optional `window` (`channel`, `op`, `value`) |
| PATCH | `/test-points/{id}` | Change `scope` or `window` (`clear_window: true` removes it) |
| PUT, DELETE | `/test-points/{id}/runs/{run_id}` | Link or unlink a run: a linked test point judges only its linked runs |
| GET | `/programs/{id}/test-points` | Every test point in the program |
| POST | `/test-plans/{id}/evaluate` | Re-run checks for the plan |
| GET | `/runs/{id}/checks` | Check results for a run |
| POST | `/test-points/{id}/close` | Close against a passing run (`run_id`, `note`) |
| GET | `/programs/{id}/verification`, `.../verification.csv` | Verification matrix |

**Live**

| Method | Path | Purpose |
|---|---|---|
| POST | `/programs/{id}/live` | Start a feed: `mavlink_udp`, `nmea_udp`, `sbs_tcp` (host, port: ADS-B receiver), `push`, `replay`, `opensky`, `ais_digitraffic`; optional `test_points` whose redlines go live |
| POST | `/live/{id}/write` | Push samples: InfluxDB line protocol (`text/plain`) or JSON |
| POST | `/live/{id}/stop` | Stop and save |
| WS | `/live/{id}/ws` | Live updates; send the bearer token as the first message |
| GET | `/connect/discovered` | Detected sources and feeds with connection state |

**Sharing and integration**

| Method | Path | Purpose |
|---|---|---|
| POST | `/runs/{id}/shares` | Share channels and a time window with a person or org |
| POST | `/shares/{id}/revoke` | Revoke |
| GET, POST | `/programs/{id}/webhooks` | Signed webhooks |
| GET, POST | `/programs/{id}/api-keys` | Program API keys |

**AI Analyst**

| Method | Path | Purpose |
|---|---|---|
| POST | `/analyst/ask` | Ask a question (`question`, optional `run_id`, `program_id`, `session_id`) |
| GET | `/analyst/status` | Provider, model and availability |
| PUT | `/analyst/provider` | `local` or `claude` (Org Admin; cloud only if the site enables it) |

## Webhooks

Webhooks deliver these events as JSON: `run.ready`, `run.failed`, `checks.failed`, `testpoint.closed`,
`finding.created`, `import.done` and `live.redline`. Each
delivery carries `X-Redline-Signature: sha256=<HMAC-SHA256 of the body with the webhook secret>`; verify it before
trusting the payload. Failed deliveries retry with exponential backoff, and every attempt is listed under the
webhook's deliveries.
