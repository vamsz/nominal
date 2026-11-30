# Hardening (P11): deploy, back up, restore, load

## Install
| Target | How |
|---|---|
| Single node / test range (air-gapped) | `python deploy/bundle.py` on a connected build machine → carry the folder → `sh install.sh` on site (verifies SHA-256 of everything, `docker load`, generates secrets on first install, waits until healthy). Includes the 2 MB `redline-edge` agent. |
| Kubernetes | `deploy/helm/redline`: app tier (API with HPA + PDB, worker, singleton live UDP service, web), migrations as a pre-upgrade Job, default-deny NetworkPolicies, non-root read-only pods. `helm lint` clean; 17 objects valid under `kubeconform -strict` (Kubernetes 1.30). Data stores HA via their operators (values.yaml documents CloudNativePG, Altinity ClickHouse, MinIO distributed, Redis Sentinel, Keycloak replicas). |

## Backup and restore drill
`python deploy/backup.py create [DIR]` — Postgres (`pg_dump -Fc`), ClickHouse samples (Native + zstd, per-run counts
taken from the file itself, so a live feed writing during the backup can't skew it), every raw object with its SHA-256,
`manifest.json` with hashes of each artifact.

`python deploy/backup.py drill DIR` — verifies the backup files' own hashes, restores into **fresh containers on an
isolated network**, then proves it. Last drill (`docs/restore-drill.json`, 2026-11-30, this lab stack):

| Check | Result |
|---|---|
| runs restored | 439 / 439 |
| raw files byte-identical (SHA-256 recomputed vs the run record) | 341 verified |
| time series restored exactly (per run vs backup snapshot) | 185 250 138 samples, 410 runs |
| no run lost samples vs its catalog | ✅ |
| audit log restored | 2 451 / 2 451 rows |
| audit log still append-only after restore | UPDATE refused |

Backup 55 s, restore + verification 79 s (1.5 GB raw, 1.4 GiB time series). Schedule `create` daily, keep copies off
the box, run `drill` monthly (ISO 27001 A.8.13; CERT-In: keep logs 180 days).

First drill run found a real gap in the *drill*, not the data: formula channels add samples beyond a run's catalog count
and a live AIS feed kept writing during the export — fixed by verifying against the exported snapshot.

## Load (CLAUDE.md budgets) — `python deploy/loadtest.py`, real Pixhawk 6X hexa flight
| Measure | Budget | Result |
|---|---|---|
| Plot query, any zoom, 16 concurrent users | < 300 ms | **p95 201 ms**, p99 263 ms, 161 q/s, 0 errors (`docs/loadtest-results.json`) |
| Same, before `--workers 4` | | p95 457 ms ❌ — one Python process; fixed |
| Single user | | p95 50 ms |
| Ingest 1 GB ULog | < 2 min on 8 cores | Not yet measured on a real 1 GB log. Real 4.3 MB / 2 870 channels / 906 k samples: 1.5 s in the worker, of which parsing 0.18 s (~9 M samples/s); the rest is per-channel cataloguing. Extrapolated from component rates (parse ~9 M/s, ClickHouse ~2.8 M rows/s) a 1 GB log is ~100 s — to be confirmed with a real large flight log. |
