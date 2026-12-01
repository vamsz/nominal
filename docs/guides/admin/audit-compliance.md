# Audit and compliance

What REDline records, how the record is protected, and how it maps to the controls auditors ask about.

**For:** Org Admins, security officers and auditors.

## The audit log

Every write, sign-in, export, share and AI query is recorded with **who** (user and email), **what** (action and
target), **when**, **from where** (IP address), and action-specific detail. Examples:

| Action | Detail recorded |
|---|---|
| `run.upload` | program, filename, SHA-256, size |
| `testpoint.close` | test point, run, SHA-256 of the raw file, note |
| `testpoint.link_run`, `testpoint.unlink_run`, `testpoint.update` | which runs a test point judges, its scope and window (before and after) |
| `upload.start`, `run.reparse` | resumable upload started; run re-parsed from its raw file |
| `share.create`, `share.view`, `share.data`, `share.export`, `share.revoke` | grantee, channels, window, expiry; each access with IP |
| `live.start`, `live.stop` | source, port, samples |
| `analyst.query` | question, tools called, grounding result, provider and model |
| `analyst.provider.set` | before and after |
| `edge.upload.start` | device, filename, size, checksum |

**Audit log** in the left rail (Org Admin) lists and filters entries. **Export** downloads them as CSV
(`/api/audit/export.csv`) for your SIEM or for an auditor.

## Protection

The audit table is **append-only, enforced by PostgreSQL**: triggers reject every UPDATE, DELETE and TRUNCATE, for
every database user the application uses. The restore drill re-checks this after every restore.

## Data integrity

- Every upload is checksummed (SHA-256) and stored in object-locked storage. REDline never modifies or deletes raw
  files.
- Closures, verification reports, dataset manifests and shares reference the raw file by checksum, so a reviewer can
  confirm years later that the evidence is the file that was signed off.

## Control mapping

| Requirement | How REDline meets it |
|---|---|
| CERT-In: keep logs 180 days | The audit log is never purged by the application; retention is set by your backup policy |
| India DPDP Act: purpose limitation, access control | Program-scoped access, deny by default, explicit scoped shares, export watermarking |
| ISO 27001 A.5.15–A.5.18 access control | Roles, program membership, SSO / MFA through Keycloak, revocable API keys and devices |
| ISO 27001 A.8.15 logging | Append-only audit log with export |
| ISO 27001 A.8.13 backup | Backup with a scripted, verified restore drill |
| ISO 27001 A.8.24 cryptography | TLS 1.2/1.3 on the single origin (app, API, WebSockets, sign-in) or at the Kubernetes ingress; raw files encrypted with MinIO SSE (AES-256); data volumes on LUKS, checked by the installer (see [Install and operate](install-operate.md#encryption-at-rest)) |
| Air-gapped operation | No external calls at runtime; the optional cloud AI requires an operator-set key and an Org Admin decision, both audited |

## Evidence for an audit

- Audit log export (CSV) for the period.
- The latest restore drill report (`docs/restore-drill.json` or your scheduled drill output).
- The security review (`docs/security-review.md`) and this documentation set.
