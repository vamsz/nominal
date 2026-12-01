# REDline security review — OWASP ASVS 4.0.3 Level 2

Reviewed 2026-11-30 against the running stack (Docker Compose) and the Helm chart; re-reviewed 2026-12-01 after
TLS, encryption at rest, resumable browser uploads and scoped test points shipped (findings 13–17). Status: ✅ met · ⚠️ partly / by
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
| 8 | CSV formula injection in exports (V5, CWE-1236) | `security.sanitize_csv_cell` escapes `=`, `+`, `-`, `@`, `\t`, `\r` across `/audit/export.csv`, `/programs/{id}/verification.csv`, `/shared/{id}/export.csv` | `api/tests/test_security_pentest.py::test_csv_formula_injection_neutralized_across_all_exports` |
| 9 | SSRF bypass via obfuscated IPv4 (`2130706433`, `0x7f000001`, `0177.0.0.1`, `127.1`) and IPv4-mapped IPv6 (`::ffff:127.0.0.1`) (V13) | `security.validate_external_url` decodes integer/octal/hex IPv4 forms, inspects `ipv4_mapped`/`sixtofour`/`teredo` on IPv6, blocks credentials and non-HTTP schemes | `api/tests/test_security_pentest.py::test_ssrf_bypass_vectors_blocked` |
| 10 | Filename traversal & `Content-Disposition` header injection + missing `Cache-Control: no-store` on sensitive endpoints (V9, V12) | `security.safe_filename` strips traversal/quotes/CR/LF; middleware sets `Cache-Control: no-store` on `/me`, `/audit*`, `/users*`, `/analyst*`, `/shares*`, `/shared*`, `/connectors*`, `*/api-keys*`, `*/webhooks*`, `*/imports*`; global exception handler hides stack traces | `api/tests/test_security_pentest.py::test_path_traversal_and_header_injection_sanitized`, `test_cross_org_idor_and_cache_control_headers` |
| 11 | Cross-program `test_point_id` IDOR in `POST /programs/{id}/findings` (V4) | Verified `TestPoint` belongs to caller's program before linking | `api/tests/test_security_pentest.py::test_cross_org_idor_and_cache_control_headers` |
| 12 | AI Analyst prompt injection, session isolation, and ungrounded citations (V4, V5, LLM01/LLM09) | Untrusted telemetry wrapped in `<untrusted_telemetry>` with tag-breakout filtering and `injection_flags`; `(org_id, user_id)` session scoping (404 to others); citation & numeric grounding verifier; per-user sliding-window rate limit (`429`); audited | `api/tests/test_analyst_hardening.py` |

## Re-review 2026-12-01: new attack surface

| # | Finding | Fix | Proof |
|---|---|---|---|
| 13 | Keycloak **master** (admin) realm reachable on the public origin through the new sign-in proxy: admin token endpoint open to password guessing from the network (V4.3.1, V14.4) | nginx proxies only `/realms/redline/` and `/resources/`; every other `/realms/` path is `404`. The admin console stays on port 8080, off the public origin (and, since finding 18, on loopback only) | live: `/realms/master/protocol/openid-connect/token` → 404, `/realms/redline/.well-known/openid-configuration` → 200 |
| 14 | Resumable uploads: declared size unbounded, open uploads per user unbounded, abandoned chunks never removed: staging storage exhaustion (V12.1.1, V11.1.4) | size ≤ 200 GiB; ≤ 10 open uploads per user or device (`429`); open uploads untouched for 7 days are marked `abandoned` and their chunks deleted | `api/tests/test_edge.py::test_upload_limits_and_abandoned_sweep` |
| 15 | A chunk body was read into memory before its length was checked (V12.1.1, V13) | nginx `client_max_body_size 17m` on chunk routes; the API also refuses `Content-Length` > 16 MiB with `413` before reading | live: 18 MB body → 413; same test |
| 16 | Kubernetes web pod would not start after the TLS change (read-only root, entry point writes config and certificate), and its nginx master ran as root (V14.1) | web image runs as uid 101 on 8080/8443 with no capabilities; Helm mounts `emptyDir` for config, cache, `/tmp`, TLS; `runAsNonRoot` | `docker exec redline-web-1 id -u` → 101; master and workers both `nginx` |
| 17 | Cross-org access to the new test-point link and scope endpoints not covered by a test (V4.2.1) | (already scoped through the plan's org) regression added | `api/tests/test_rangetest.py::test_scoped_limits_link_and_window`: other org's admin → 404 |

Also verified live on 2026-12-01: TLS 1.0 and 1.1 refused (alert 70, protocol version), TLS 1.2 negotiates
`ECDHE-ECDSA-AES256-GCM-SHA384`, TLS 1.3 `TLS_AES_256_GCM_SHA384`; security headers present on HTTPS; `npm audit
--omit=dev` 0 vulnerabilities; `pip-audit` on the API image: no known vulnerabilities.

## Third pass 2026-12-01: full ASVS L2 sweep + offline install rehearsal

Method: every route scanned for auth and role checks (AST), every ID taken from a request traced to an org/program
check, injection sinks grepped (SQL f-strings, `eval`, XML, archives, `innerHTML`), HTML reports checked for
unescaped user text, realm settings dumped, internal services probed from inside the API container, dependency
scans, and a clean offline install on an encrypted box.

| # | Sev | Finding | Fix | Proof |
|---|---|---|---|---|
| 18 | High | Keycloak `:8080` (master realm + admin console) and the MinIO console `:9001` published on **every interface over plain HTTP**: admin passwords in clear on the range LAN (V9.1.1, V4.3.1) | both bound to `127.0.0.1`; remote admins use an SSH tunnel (`ssh -L 8080:localhost:8080 site`) | `docker ps`: `127.0.0.1:8080->8080`, `127.0.0.1:9000-9001->9000-9001` |
| 19 | Med | Live WebSocket authorised once, then streamed forever: an expired token or a member removed from the program kept receiving live telemetry (V3.3, V4.1) | re-checks token + membership every 60 s, closes `1008`; the browser reconnects with a fresh token | `test_live.py::test_live_socket_drops_viewer_when_token_expires` |
| 20 | Med | SSRF filter allowed REDline's own services (`keycloak`, `api`, `clickhouse`, `minio`, `redis`): webhooks / URL imports could probe them, e.g. Keycloak and the API answered (V12.6, V5.2.6) | blocked by name and by resolved address, names taken from the deployment's own connection settings (compose and Helm); range LAN addresses stay allowed for webhooks | `test_security_pentest.py::test_ssrf_cannot_reach_redline_own_services`; live: `http://keycloak:8080/` and its IP refused, `http://192.168.1.50/` allowed |
| 21 | Med | MAVLink / NMEA UDP feeds recorded packets from **any** host on the network: a second sender could inject samples into the test record and trip or mask live redlines (V11.1, data integrity) | a feed records only its first sender (or `allow_from`); others are dropped before parsing and noted once on the run | `test_live.py::test_udp_feed_records_only_its_first_sender`, `::test_udp_datagrams_from_another_host_are_dropped_before_parsing` (real sockets); browser `connect.spec.ts` |
| 22 | Med | **Inviting a user failed (500)** since the password policy: the one-time password often lacked a digit / capital / symbol | generator always satisfies the realm policy | `test_security_pentest.py::test_invite_temp_password_meets_the_realm_password_policy`; `deploy/smoke.py` invite → first sign-in |
| 23 | Med | **Fresh installs could not start Keycloak**: the policy rejected the demo users' plain passwords at realm import | realm ships PBKDF2-SHA512 hashes | `deploy/rehearse_offline.sh` passed |
| 24 | Low | Site installs accepted sign-in redirects to `http://localhost:5173` / `:3000` / `:3443` (a local page on a user's machine could receive their sign-in) (V3.5, OAuth BCP) | dev origins are `${DEV_ORIGIN_*}` placeholders; the installer sets them to the site address | fresh Keycloak: dev → 200; site → `localhost` redirect 400 |
| 25 | Low | Any program member (analyst) could delete anyone's saved workbook (V4.1.3) | only the author or a writer | `test_rangetest.py::test_limits_formulas_workbooks_validation_and_refresh` |
| 26 | Ops | nginx resolved `api` / `keycloak` once at start: after an upgrade recreated the API, the site answered 502 until web was restarted (V14 availability) | upstreams re-resolved per request (10 s); Helm passes fully qualified names | recreate `api` with web untouched → 200 after 8 s |
| 27 | Ops | Installer: LUKS check failed on stacked mounts; reported "up" before sign-in worked; backup failed on Linux (folder permissions) | fixed (see hardening.md) | offline rehearsal passed |

Checked and fine: JWT validation (RS256 pinned, `iss`/`aud`/`exp`); API keys hashed + constant-time; webhook redirects
re-validated per hop; formula language has no `eval` and float-only constants; every ID taken from a body is scoped to
the caller's org/program; every HTML report escapes user text, and CSP applies to `/api` too; no `innerHTML` with user
data; Share Portal clamps channels and window on every read, checks expiry/revocation per request; edge requests
Ed25519-signed; `/api/metrics` unreachable via path tricks; no archive formats accepted; no CORS; `npm audit` 0,
`pip-audit` 0.

Accepted / open:
- **MFA is available but not enforced** (ASVS L2 expects it for privileged users). Decision pending: require TOTP for
  org admins (Keycloak conditional OTP) or for everyone.
- **Demo accounts** with known passwords ship in site installs. Decision pending: replace with one generated first admin.
- Signed video links are bearer URLs valid 6 h and not revocable (members only, never shared externally).
- Edge requests can be replayed inside the ±5 min window; every edge write is idempotent.

## Pen-test verification matrix (automated regression)

| Control / Attack Class | Endpoint / Module | Verification Test |
|---|---|---|
| CSV formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`) | `/audit/export.csv`, `/verification.csv`, `/shared/{id}/export.csv` | `test_security_pentest.py::test_csv_formula_injection_neutralized_across_all_exports` |
| SSRF obfuscation & IPv6-mapped bypasses | `connections.check_url` / `security.validate_external_url` | `test_security_pentest.py::test_ssrf_bypass_vectors_blocked` |
| SQLi / ClickHouse injection & malformed UUIDs | `/search`, `/fleet/trend`, `/runs/{id}/data`, `/runs/{id}/values` | `test_security_pentest.py::test_sqli_and_malformed_ids_never_leak_errors` |
| Path traversal & `Content-Disposition` injection | `/programs/{id}/runs`, `/verification.csv`, `/shared/{id}/export.csv` | `test_security_pentest.py::test_path_traversal_and_header_injection_sanitized` |
| JWT `alg=none` & wrong issuer/audience | `auth.py` | `test_security_pentest.py::test_jwt_algorithm_confusion_and_invalid_tokens_rejected` |
| Upload size / open-upload cap, abandoned sweep, oversize chunk `413` | `/programs/{id}/uploads`, `/uploads/{id}/chunks/{n}`, `/edge/uploads` | `test_edge.py::test_upload_limits_and_abandoned_sweep` |
| Cross-org & cross-program IDOR + `Cache-Control: no-store` | `/findings`, `/analyst/sessions/*`, `/me`, `/audit`, `/users`, `/shared`, `/api-keys` | `test_security_pentest.py::test_cross_org_idor_and_cache_control_headers` |
| Prompt injection & ungrounded LLM citations | `/analyst/ask`, `/analyst/chat`, `analyst_rag.py` | `test_analyst_hardening.py::test_prompt_injection_delimiters_and_grounding_verifier` |
| Analyst session isolation & rate limit (`429`) | `/analyst/sessions*`, `/analyst/ask` | `test_analyst_hardening.py::test_session_lifecycle_and_strict_user_org_isolation`, `test_analyst_rate_limit` |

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
| V8 Data protection | ✅ | Share Portal: scoped, expiring, revocable, watermarked, every access audited. Raw files encrypted by MinIO SSE (AES-256, site key; default bucket encryption set by the API); the offline installer refuses a Docker root that is not on LUKS / dm-crypt |
| V9 Communication | ✅ | Single-node install serves TLS 1.2/1.3 only for app, API, WebSockets and sign-in on one origin (self-signed on first start, replaced by the site certificate); `TLS_REDIRECT=1` redirects HTTP and sends HSTS. Helm: TLS at the ingress |
| V10 Malicious code | ✅ | Locked dependencies (`package-lock.json`, `Cargo.lock`); no CDN or runtime downloads; scans clean (fix 5) |
| V11 Business logic | ✅ | Rate limit (fix 2); idempotent ingest (same bytes → same run); resumable uploads verify every chunk and the whole file |
| V12 Files | ✅ | Raw files never executed or served inline from user-controlled names; object keys sanitised; video served via short-lived signed links with fixed content types; upload size, chunk size and open uploads bounded (fixes 14, 15) |
| V13 API | ✅ | Everything authenticated (only `/health*`, `/media/{signed}`, signed `/edge/*`); edge requests signed + ±5 min replay window; metrics not exposed through the proxy |
| V14 Configuration | ✅ | Secrets only from env / Kubernetes secrets; `server_tokens off`; CSP, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy; containers non-root, read-only root FS, all capabilities dropped (Helm) |

## Open items (tracked, not hidden)

- ~~CSP origins templated for `localhost`~~: fixed, sign-in is on the same origin and the CSP is `'self'` only.
- ~~Web pod runs the nginx master as root~~: fixed (finding 16).
- **Pen test**: automated pen-test & ASVS regression suite (`api/tests/test_security_pentest.py`) and AI security eval suite (`api/tests/test_analyst_hardening.py`) pass on every run; an external CERT-In empanelled pen test is still required before first production deployment.
- ~~Ingest budget at 1 GB~~: measured on real ULog logs (`deploy/bench_ulog.py`): 1,249 MB in 85.1 s; one 314 MB log in 24.3 s (2026-12-02).
