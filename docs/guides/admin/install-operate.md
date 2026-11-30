# Install and operate

Deploy REDline on a single server, on an air-gapped site from an offline bundle, or on Kubernetes; then back it up and
prove the backup restores.

**For:** IT and platform administrators.

## Choose a deployment

| Target | Use when | How |
|---|---|---|
| Single server, connected | Evaluation, a lab with internet access | `docker compose` ([Getting started](../getting-started.md)) |
| Single server, air-gapped | Test ranges, classified labs | Offline bundle (below) |
| Kubernetes | Several teams, high availability | Helm chart `deploy/helm/redline` |

## Offline bundle (air-gapped)

On a connected build machine:

```sh
python deploy/bundle.py
```

This produces one folder with every container image (`docker save`), the compose file, the edge agent binary, and a
SHA-256 manifest. Carry it to the site on approved media, then:

```sh
sh install.sh
```

The installer verifies every file against the manifest, loads the images, generates secrets on first install, starts
the stack and waits until it is healthy. Nothing is downloaded at install time or at runtime: no CDN, no telemetry,
no update checks.

## Kubernetes

`deploy/helm/redline` deploys the application tier: API with autoscaling and a disruption budget, worker, a
singleton live service for UDP, and the web tier. Migrations run as a pre-upgrade job. Pods run as non-root with
read-only file systems behind default-deny network policies. TLS terminates at the ingress with your PKI certificate
(`ingress.tlsSecret`).

Run the data stores highly available with their operators; `values.yaml` documents CloudNativePG (PostgreSQL),
Altinity (ClickHouse), MinIO distributed mode, Redis Sentinel and Keycloak replicas.

## Before production

These are not yet applied by the single-server install and must be done by the installer:

1. **TLS.** Put the stack behind a TLS-terminating reverse proxy with the site certificate, or use the Kubernetes
   ingress. The single-server web container serves plain HTTP on its own.
2. **Encryption at rest.** Encrypt the volumes that hold PostgreSQL, ClickHouse and MinIO data (LUKS or the
   platform's disk encryption), and enable MinIO server-side encryption with a KMS.
3. **Identity.** Replace the demo users, connect LDAP / Active Directory, enforce MFA.
4. **Secrets.** Keep `deploy/.env` readable by root only, or move secrets to Vault.

See the [architecture review](../../architecture/review-2026-12.md), findings 4 and 5.

## Backup and restore

```sh
python deploy/backup.py create /backups/redline-$(date +%F)
python deploy/backup.py drill  /backups/redline-2026-12-01
```

`create` writes a PostgreSQL dump, the ClickHouse samples, every raw object with its SHA-256, and a manifest with the
hash of each artifact.

`drill` verifies the backup's own hashes, restores into fresh containers on an isolated network, and proves the
restore: run count, raw files byte-identical by checksum, sample counts per run, audit log row count, and that the
restored audit log still refuses updates.

Run `create` daily and keep copies off the server. Run `drill` monthly and keep its JSON report as evidence
(ISO 27001 A.8.13). The last drill: 439 runs, 341 raw files verified, 185 million samples, 2,451 audit rows, in
79 seconds.

## Health and monitoring

| Endpoint | Purpose |
|---|---|
| `/api/health` | Liveness |
| `/api/health/ready` | Readiness: the metadata database answers |
| `/api/metrics` | Prometheus metrics |
| **System** page (Org Admin) | Live status of every backing service |

All services log structured JSON. Point your log collector at the container logs.

## Common operations

- **Update:** load the new images (or `git pull` and build), then `docker compose up -d`. The API applies database
  migrations on start.
- **Recreate one service:** always with `--no-deps`, so dependent services such as Keycloak keep their database
  connection: `docker compose up -d --no-deps --force-recreate api`.
