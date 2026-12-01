# Getting started

Install REDline on one machine, sign in, create a program and look at your first flight log. About 15 minutes,
most of it waiting for container images.

**For:** whoever installs REDline for a team, or an engineer evaluating it on a laptop.

## What you need

- A Linux server or a Windows / macOS machine with Docker Engine 24+ and Docker Compose v2.
- 8 CPU cores and 16 GB RAM for comfortable use (4 cores / 8 GB works for evaluation).
- 50 GB free disk plus room for your data. Raw files are kept forever.
- For the AI Analyst (optional): an NVIDIA GPU with 8 GB+ and [Ollama](https://ollama.com) or vLLM.

No internet access is needed at runtime. For an air-gapped site, use the offline bundle described in
[Install and operate](admin/install-operate.md).

## 1. Configure

```sh
git clone <your REDline repository> redline && cd redline
cp deploy/.env.example deploy/.env
```

Edit `deploy/.env` and set every password (`POSTGRES_PASSWORD`, `CLICKHOUSE_PASSWORD`, `MINIO_ROOT_PASSWORD`,
`KEYCLOAK_ADMIN_PASSWORD`, ...). The stack refuses to start while a required secret is missing.

## 2. Start

```sh
docker compose -f deploy/docker-compose.yml up -d --build
```

When `docker compose ps` shows the `api` service as `healthy`, open **http://localhost:3000**.

| Address | What |
|---|---|
| http://localhost:3000 | REDline |
| https://localhost:3443 | The same over TLS, with a self-signed certificate (for a site install, see [TLS](admin/install-operate.md#tls)) |
| http://localhost:3000/api/docs | API reference (OpenAPI) |
| http://localhost:8080/admin | Keycloak administration (users, SSO, MFA) |

## 3. Sign in

The development realm includes four users, one per role:

| User | Password | Role |
|---|---|---|
| `admin` | `demo-admin` | Org Admin |
| `lead` | `demo-lead` | Program Lead |
| `engineer` | `demo-engineer` | Test Engineer |
| `analyst` | `demo-analyst` | Analyst |

Replace them with your directory (LDAP / Active Directory) or SSO before real use. See
[Users, roles and access](admin/users-access.md).

The first time you sign in, REDline asks **What are you testing?** Pick your sector, and only its apps are shown.
Switch any time with the sector menu in the top bar. The choice is remembered per browser.

| Sector | Shows | Hides |
|---|---|---|
| Defense | Autonomy, avionics ICDs (Ch10 / 1553 / 429), HIL benches, MAVLink ground stations, ADS-B air picture | Sea & Maritime, chart plotters, AIS |
| Maritime | Sea & Maritime, Autonomy, OpenCPN / Signal K / AIS, ArduSub / Rover ground stations | avionics ICDs, HIL benches, ADS-B |
| Space | avionics ICDs, HIL benches, ADS-B air picture; static fire analysis on any run with thrust data | Sea & Maritime, Autonomy, drone ground stations |
| Everything | every app | nothing |

Hiding is only a view: data, links and access rights are the same in every sector, and a run's own tabs (static
fire, maritime, replay) appear whenever its data calls for them.

## 4. Create a program

Sign in as `lead`. Open **Programs** in the left rail and create a program, for example `UAS-7 flight test`.
A program is the unit of access: members of a program see its data, nobody else does.

## 5. Import a flight log

Open **Import** in the left rail, choose the program, and drop a file. To try it with real data, use
`testdata/real/px4_v6x_hexa_flight.ulg` (a genuine 93-second hexacopter flight, Pixhawk 6X, PX4 v1.17).

The import queue shows the file moving through *queued*, *parsing* and *ready*. A 4 MB log takes a few seconds.

## 6. Look at the data

Open the run. The **Overview** shows the key signals stacked on one time axis with a shared cursor:

- Drag across a plot to zoom; every plot follows.
- Press **Z** to reset zoom, **←** / **→** to pan by a quarter window.
- Press **C** to overlay another run (channels are matched by name).
- **Channels** lists every channel with unit, sample count and range. Click one to plot it.
- **Checks & events** shows limit results and messages the vehicle logged.

That is the whole loop: file in, plots in seconds, nothing installed on the engineer's machine.

## Next

- Set limits so every upload is checked automatically: [Test campaign workflow](test/campaign-workflow.md)
- Stream from a ground station during a test: [Connect a source](live/connect-sources.md)
- Learn the terms: [Glossary](../reference/glossary.md)
