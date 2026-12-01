# Hardening (P11): deploy, back up, restore, load

## Install
| Target | How |
|---|---|
| Single node / test range (air-gapped) | `python deploy/bundle.py` on a connected build machine → carry the folder → `sh install.sh` on site (verifies SHA-256 of everything, `docker load`, generates secrets on first install, waits until healthy). Includes the 2 MB `redline-edge` agent. Rehearsed offline on a clean LUKS-encrypted Linux box (`deploy/rehearse_offline.sh`): passed 2026-12-01, install 65 s, 0 image pulls. |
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

## Offline install rehearsal (2026-12-01) — `sh deploy/rehearse_offline.sh`
Fresh Docker-in-Docker box, `--network none`, Docker root on LUKS2. It found 4 real install bugs, all fixed:

| Found | Fix |
|---|---|
| Keycloak could not start on a **fresh** install: the ASVS password policy rejected the demo users' plain passwords during realm import (existing installs were unaffected, and CI does not start Keycloak) | Realm ships PBKDF2-SHA512 hashes (Keycloak's format); same sign-in, policy unchanged |
| The encryption check refused a real LUKS root when another mount sat under it (`findmnt` returned 2 lines) | Use the top mount; strip bind-mount `[subdir]` |
| "REDline is up" was printed before sign-in worked | The installer also waits for the realm; prints diagnostics on timeout |
| Backup failed on Linux: the API image's non-root user could not write the operator's backup folder | The backup helper runs as the caller's uid |

Result: install 65 s, HTTPS + sign-in, real PX4 log imported (2,870 channels), backup + restore drill passed,
10 images from the bundle, 0 pulls.

## Load (CLAUDE.md budgets) — `python deploy/capacity.py`, real 2-hour PX4 flight (47.7 M samples)
| Measure | Budget | Result |
|---|---|---|
| Plot query, any zoom, single user | < 300 ms | p50 39 ms, p95 63 ms |
| 8 users back to back (no think time) | p95 < 300 ms | **p95 208 ms**, 70 q/s, 0 errors (`docs/capacity-results.json`) |
| 16 / 32 / 64 users back to back | | p95 340 / 595 / 1,076 ms; server saturates at about 90 q/s, 0 errors |
| 16 users during a 1.25 GB import | | p95 516 ms; import 126 s (65 s alone) |
| Limits written down | | [Performance → Capacity](guides/admin/performance.md#capacity) |
| Ingest 1 GB ULog | < 2 min on 8 cores | **85.1 s** for 4 real PX4 Flight Review logs together (1,249 MB, 285 M samples, worker capped at 8 CPUs, compiled build with min/max rollups; `deploy/bench_ulog.py`, `docs/bench-ulog-1gb.json`, 2026-12-02). One 314 MB log alone: 24.3 s, so a single 1 GB file is about 78 s. Public PX4 logs cap at ~300 MB, so no single real 1 GB ULog exists to test. | |
