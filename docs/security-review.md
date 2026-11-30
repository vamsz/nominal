# REDline security review — OWASP ASVS 4.0.3 Level 2

Reviewed 2026-11-30 against the running stack (Docker Compose) and the Helm chart. Status: ✅ met · ⚠️ partly / by
deployment · ❌ open. Every ✅ below points at the control in code or config and, where possible, the test that proves it.

## Findings fixed in this review

| # | Finding | Fix | Proof |
|---|---|---|---|
| 1 | No password policy in the Keycloak realm (V2.1) | `length(12)`, upper/lower/digit/special, not the username, history 5; brute-force lockout after 10 failures, 15 min max wait | `deploy/keycloak/redline-realm.json`; applied live with `kcadm` |
| 2 | No API rate limit (V11.1.4 anti-automation, V13) | nginx `limit_req` 300 r/s per client address, burst 600, `429` | flood from one address: 2 565 / 4 000 requests refused; 16-user load test still 0 errors |
| 3 | No HSTS (V9.1) | `Strict-Transport-Security max-age=31536000; includeSubDomains` | `web/nginx.conf` |
| 4 | API ran as one process: 16 concurrent users pushed plot p95 to 457 ms (V11 / availability) | `--workers ${API_WORKERS:-4}`; Helm `api.workers` + HPA | `docs/loadtest-results.json`: p95 201 ms |
| 5 | Base-image `pip` 25.0.1 with 12 advisories (V14.2) | pip upgraded at image build | `pip-audit` on the API image: app dependencies 0 known vulnerabilities; `npm audit --omit=dev`: 0 |
| 6 | Share Portal pre-ticked the channels on screen: more than intended could leave the program (V4, V8) | sharing starts empty; only ticked channels go | `web/e2e/share.spec.ts` asserts exactly 2 rows reach the grantee |
| 7 | `.mp4` name with junk bytes accepted as an upload (V12.1) | MP4 must carry its `ftyp` box; Ch10, TS, ULog etc. by magic bytes | `api/tests/test_runs.py::test_run_access_control` |

## Chapter by chapter

| ASVS | Status | How |
|---|---|---|
| V1 Architecture | ✅ | Deny-by-default access (`api/app/access.py`); one ingest path for every source (`ingest.store_run`); raw data immutable (MinIO object lock) |
| V2 Authentication | ✅ | Keycloak only (OIDC + PKCE, MFA/TOTP available, LDAP/AD federation); no passwords in REDline; policy + lockout (fix 1); invite-only accounts |
| V3 Session | ✅ | Short-lived JWTs (Keycloak defaults), validated per request (RS256 pinned, `iss`, `aud`, `exp`) in `api/app/auth.py`; tokens in sessionStorage, not cookies (no CSRF surface) |
| V4 Access control | ✅ | Org scoping on every query, program membership + roles, external viewers only via Share grants; cross-org returns 404 (no existence leak). Tested in every API suite (`as_user(other_org, ...)` → 404) |
| V5 Validation | ✅ | Pydantic models on every write; uploads detected by magic bytes; CSV mappings, ICDs, KLV and Ch10 parsed defensively (length checks, checksums, "not decoded" instead of guessing) |
| V6 Cryptography | ✅ | SHA-256 for integrity; Ed25519 device signatures (`cryptography`); HMAC-SHA256 media links; no home-made crypto |
| V7 Errors & logging | ✅ | Append-only audit log (Postgres trigger refuses UPDATE/DELETE, re-proven by the restore drill); who/what/when/IP; structured JSON request logs; no stack traces to clients |
| V8 Data protection | ⚠️ | Share Portal: scoped, expiring, revocable, watermarked, every access audited. Encryption at rest is a deployment control: MinIO SSE-KMS + encrypted volumes (LUKS / cloud KMS) — required in the install checklist |
| V9 Communication | ⚠️ | HSTS (fix 3); Helm ingress terminates TLS with site PKI. The single-node compose ships plain HTTP for the lab; production must sit behind TLS (install checklist) |
| V10 Malicious code | ✅ | Locked dependencies (`package-lock.json`, `Cargo.lock`); no CDN or runtime downloads; scans clean (fix 5) |
| V11 Business logic | ✅ | Rate limit (fix 2); idempotent ingest (same bytes → same run); resumable uploads verify every chunk and the whole file |
| V12 Files | ✅ | Raw files never executed or served inline from user-controlled names; object keys sanitised; video served via short-lived signed links with fixed content types |
| V13 API | ✅ | Everything authenticated (only `/health*`, `/media/{signed}`, signed `/edge/*`); edge requests signed + ±5 min replay window; metrics not exposed through the proxy |
| V14 Configuration | ✅ | Secrets only from env / Kubernetes secrets; `server_tokens off`; CSP, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy; containers non-root, read-only root FS, all capabilities dropped (Helm) |

## Open items (tracked, not hidden)

- **CSP origins** are templated for `localhost` in the lab image; production builds must set the site hostname (Helm ingress host).
- **Web pod** runs the nginx master as root to bind :80 (capabilities limited to bind + setuid/gid); move to an unprivileged nginx base listening on 8080.
- **Pen test**: this review is a self-assessment; an external CERT-In empanelled pen test is still required before first deployment.
- **Ingest budget at 1 GB**: measured on real 4.3 MB logs (parse ~9 M samples/s; per-file overhead ~1.3 s for 2 870 channels); a 1 GB real log has not been run yet — see `docs/hardening.md`.
