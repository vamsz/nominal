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

The installer:

1. verifies every file against the manifest;
2. refuses to continue unless the Docker data root is on an encrypted (LUKS / dm-crypt) volume (see
   [Encryption at rest](#encryption-at-rest); `REDLINE_ALLOW_UNENCRYPTED=1` for a lab box with no controlled data);
3. loads the images;
4. on first install, generates every secret, the MinIO encryption key, and TLS settings for this host into `.env`;
5. installs the licence from `redline.lic` next to `install.sh` (see [Licence](#licence)); it stops if there is none;
6. starts the stack and waits until the API is ready **and** sign-in (Keycloak) answers, then prints the HTTPS
   address. If that takes more than 5 minutes it prints container states and the last Keycloak and API log lines.

Nothing is downloaded at install time or at runtime: no CDN, no telemetry, no update checks. Every service restarts
on its own after a reboot or crash (`restart: unless-stopped`).

**Rehearse before going to site.** `sh deploy/rehearse_offline.sh` installs the bundle on a clean Linux box with
no network at all (`--network none`) and its Docker root on a LUKS2 volume. It then checks:

- HTTP redirects to HTTPS, and the site certificate verifies;
- a user signs in and a real PX4 log imports;
- a backup is created, and a restore drill passes;
- no image was pulled.

The run on 2026-12-01 passed: install took about 65 s, 10 images, 0 pulls.

## Licence

REDline ships as compiled binaries: the API, worker and live images hold one native module (`app.*.so`, compiled
with Nuitka), the web app is a minified build, and the edge agent is a Rust binary. No source code is in the bundle,
and the API image build fails if a `.py` file of ours ends up in it. Migrations ship as bytecode only.

The compiled services refuse to start without a valid licence: a signed file (`redline.lic`) holding the customer
name, an expiry date and a user limit. It is checked offline against a public key built into the binary, so it
needs no network. When it expires, the API answers 402 and stores nothing new. Health checks still answer, and no
data is touched. Inviting users beyond the limit also answers 402. `GET /api/health/ready` shows the licence.

Vendor side only (the signing key stays on the vendor's machine; back it up offline):

```sh
python deploy/licence.py keygen                       # once; prints the public key to build into api/app/licence.py
python deploy/licence.py issue "Customer name" 365 50 > redline.lic   # days, max users
```

To renew, put the new `redline.lic` next to `install.sh` and run `sh install.sh` again (it keeps `.env` and the data).
On Kubernetes, set the `REDLINE_LICENSE` key in the `redline-secrets` secret.

## TLS

The web container terminates TLS for everything a browser or client touches: the app, the API, live WebSockets and
Keycloak sign-in, all on one origin. Keycloak is served under `/realms/...` through the same server, so one
certificate covers the whole site. The Keycloak admin console stays on its own port (8080) and is not on the public
origin.

| Setting (`deploy/.env`) | Default | Site install |
|---|---|---|
| `PUBLIC_URL` | `http://localhost:3000` | `https://redline.range.local:3443`: the address people use; sign-in redirects and token issuer follow it |
| `TLS_REDIRECT` | `0` | `1`: plain HTTP answers only with a redirect to HTTPS, and HSTS is sent |
| `TLS_HOSTNAME` | `localhost` | the host name in the self-signed certificate |
| `HTTPS_PORT`, `HTTP_PORT` | `3443`, `3000` | the published ports |

On first start, the web container generates a self-signed certificate (ECDSA P-256, valid 825 days) so the site is
never served without TLS. **Replace it with the site PKI certificate:**

```sh
docker cp site.crt redline-web-1:/etc/nginx/tls/tls.crt   # full chain, PEM
docker cp site.key redline-web-1:/etc/nginx/tls/tls.key   # PEM, unencrypted
docker exec -u 0 redline-web-1 chown 101:101 /etc/nginx/tls/tls.crt /etc/nginx/tls/tls.key
docker restart redline-web-1
```

The files live in the `tls` volume and survive upgrades. Protocols are TLS 1.2 and 1.3 only. The web container runs
as the unprivileged `nginx` user (uid 101), so the key must belong to uid 101.

**Upgrading from a release before 2026-12-01:** the `tls` volume was written by a root-run image. Run once before
starting the new web container: `docker run --rm -v redline_tls:/t alpine chown -R 101:101 /t`. The web container
prints this command and stops if it is needed.

If you change `PUBLIC_URL` on an existing install, add the new address to the `redline-web` client's redirect URIs
and web origins in the Keycloak admin console (new installs pick it up from the realm import).

## Encryption at rest

| Data | Protection |
|---|---|
| Raw files and video (MinIO) | Server-side encryption, AES-256, with the site key `MINIO_KMS_SECRET_KEY`. The API sets default encryption on its buckets at startup; every new object is encrypted. |
| PostgreSQL, ClickHouse, MinIO volumes | The Docker data root on a LUKS volume, checked by the installer. |
| Backups | Written by `deploy/backup.py`; store them on encrypted media. |

**Keep `MINIO_KMS_SECRET_KEY` safe and separate from the data.** Without it the raw files cannot be read. Back up
`deploy/.env` (or the key alone) to a different medium from the data backups.

To put the Docker root on LUKS on a new server (example; adapt device names):

```sh
cryptsetup luksFormat /dev/nvme1n1
cryptsetup open /dev/nvme1n1 redline-data
mkfs.ext4 /dev/mapper/redline-data && mount /dev/mapper/redline-data /var/lib/docker
# add to /etc/crypttab and /etc/fstab, then install Docker and run install.sh
```

Objects stored before encryption was enabled stay readable and are not re-encrypted (raw objects are immutable). A
site that needs everything encrypted installs fresh with the key set.

Large or multi-site installs should use MinIO KES backed by the site HSM or KMS instead of a static key.

## Admin consoles

The Keycloak admin console (`:8080`) and the MinIO console (`:9001`) listen on the server's loopback only. From
an admin workstation:

```sh
ssh -L 8080:localhost:8080 -L 9001:localhost:9001 admin@redline-server
# then open http://localhost:8080/admin/ and http://localhost:9001
```

Installs made before 2026-12-01 keep the sign-in redirect addresses they were created with. In the Keycloak admin
console, under Clients → `redline-web`, remove the `localhost` entries from Valid redirect URIs and Web origins.

## Kubernetes

`deploy/helm/redline` deploys the application tier: API with autoscaling and a disruption budget, worker, a
singleton live service for UDP, and the web tier. Migrations run as a pre-upgrade job. Pods run as non-root with
read-only file systems behind default-deny network policies. TLS terminates at the ingress with your PKI certificate
(`ingress.tlsSecret`).

Run the data stores highly available with their operators; `values.yaml` documents CloudNativePG (PostgreSQL),
Altinity (ClickHouse), MinIO distributed mode, Redis Sentinel and Keycloak replicas.

## Before production

1. **Certificate.** Replace the self-signed certificate with the site certificate (see [TLS](#tls)).
2. **Identity.** Replace the demo users, connect LDAP / Active Directory, enforce MFA.
3. **Secrets.** Keep `deploy/.env` readable by root only, or move secrets to Vault. Back up the MinIO key separately.
4. **Kubernetes:** use an encrypted StorageClass for the data stores and MinIO KES for object encryption.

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
- **Recompress samples after upgrading:** the samples table uses time-series codecs (DoubleDelta for time, Gorilla
  for values; about 40 % smaller). Data written before the upgrade keeps the old encoding until ClickHouse merges it.
  To recompress everything now, in a maintenance window:
  `docker exec redline-clickhouse-1 clickhouse-client -u redline --password "$CLICKHOUSE_PASSWORD" -q "OPTIMIZE TABLE samples FINAL"`.
