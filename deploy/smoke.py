"""Real browser-style PKCE login against Keycloak, then drive the API through the web proxy."""
import base64, hashlib, html, http.cookiejar, json, re, secrets, sys, urllib.parse, urllib.request

KC = "http://localhost:8080/realms/redline/protocol/openid-connect"
APP = "http://localhost:3000"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def login(user, pw, new_pw=None):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"client_id": "redline-web", "redirect_uri": APP + "/", "response_type": "code",
                                "scope": "openid profile email", "code_challenge": challenge,
                                "code_challenge_method": "S256", "state": "x"})
    page = op.open(f"{KC}/auth?{q}").read().decode()
    for c in jar: c.secure = False  # browsers treat localhost as secure; urllib does not
    action = html.unescape(re.search(r'action="([^"]+)"', page).group(1))
    form = {"username": user, "password": pw}
    for _ in range(2):  # 2nd pass = Keycloak's forced "update password" page for invited users
        try:
            page = op.open(action, urllib.parse.urlencode(form).encode()).read().decode()
        except urllib.error.HTTPError as e:
            loc = e.headers["location"]
            if loc.startswith(APP):
                break
            page = op.open(loc).read().decode()  # redirected to a Keycloak required-action page
        if not new_pw or "password-new" not in page:
            sys.exit(f"login failed for {user}")
        action = html.unescape(re.search(r'action="([^"]+)"', page).group(1))
        form = {"password-new": new_pw, "password-confirm": new_pw}
    code = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["code"][0]
    tok = json.load(op.open(f"{KC}/token", urllib.parse.urlencode({
        "grant_type": "authorization_code", "client_id": "redline-web", "code": code,
        "redirect_uri": APP + "/", "code_verifier": verifier}).encode()))
    return tok["access_token"]


def call(tok, method, path, body=None):
    req = urllib.request.Request(APP + "/api" + path, method=method,
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"authorization": f"Bearer {tok}", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and "json" in r.headers.get("content-type", "") else raw)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


admin, lead, analyst = login("admin", "demo-admin"), login("lead", "demo-lead"), login("analyst", "demo-analyst")
for t in (admin, lead, analyst):
    assert call(t, "POST", "/me/login")[0] == 204
print("me(lead):", call(lead, "GET", "/me"))

name = "E2E-" + secrets.token_hex(3)
s, p = call(lead, "POST", "/programs", {"name": name, "description": "end-to-end check"})
print("create program:", s, p["name"] if s == 201 else p)
s, m = call(lead, "POST", f"/programs/{p['id']}/members", {"email": "analyst@demo.in", "role": "analyst"})
print("add member:", s, m)
print("analyst sees:", [x["name"] for x in call(analyst, "GET", "/programs")[1]])
print("analyst create (expect 403):", call(analyst, "POST", "/programs", {"name": "nope"})[0])
print("lead reads audit (expect 403):", call(lead, "GET", "/audit")[0])
audit = call(admin, "GET", "/audit")[1]
print("audit (latest 8):")
for a in audit[:8]:
    print(f"  {a['at'][:19]}  {a['actor_email']:<18} {a['action']:<20} ip={a['ip']}")
print("csv export:", call(admin, "GET", "/audit/export.csv")[0])

# invite-only onboarding: admin invites → invitee signs in with temp password → forced to set a new one
email = f"invitee-{secrets.token_hex(3)}@demo.in"
s, inv = call(admin, "POST", "/users/invite", {"email": email, "first_name": "New", "last_name": "Hire", "role": "analyst"})
print("invite:", s, {k: inv[k] for k in ("email", "role")} if s == 201 else inv,
      "| temp password issued" if s == 201 and inv["temporary_password"] else "| emailed")
print("lead invites (expect 403):", call(lead, "POST", "/users/invite", {**{"email": "x@demo.in"}, "first_name": "x", "role": "analyst"})[0])
print("re-invite same email (expect 409):", call(admin, "POST", "/users/invite", {"email": email, "first_name": "x", "role": "analyst"})[0])
newbie = login(email, inv["temporary_password"], new_pw="Str0ng-" + secrets.token_hex(6))
print("invitee /me:", call(newbie, "GET", "/me")[1])

# ---- P1: upload → MinIO → worker → ClickHouse → downsampled plot data ----
import pathlib, tempfile, time  # noqa: E401,E402
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "testdata"))
import make_testdata  # noqa: E402


def upload(tok, pid, path, dbc=None):
    boundary = secrets.token_hex(12)
    parts = [("file", path)] + ([("dbc", dbc)] if dbc else [])
    body = b"".join(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{f.name}\"\r\n"
                    f"Content-Type: application/octet-stream\r\n\r\n".encode() + f.read_bytes() + b"\r\n"
                    for field, f in parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
        "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req) as r:
        return r.status, json.load(r)


tmp = pathlib.Path(tempfile.mkdtemp())
make_testdata.make_ulog(tmp / f"sortie-{secrets.token_hex(3)}.ulg", 600)
make_testdata.make_csv(tmp / f"bench-{secrets.token_hex(3)}.csv", 600)
make_testdata.make_tlog(tmp / f"gcs-{secrets.token_hex(3)}.tlog", 600)
make_testdata.make_candump(tmp / f"motor-{secrets.token_hex(3)}.log", 60)
make_testdata.make_blf(tmp / f"motor-{secrets.token_hex(3)}.blf", 60)
dbc_file = tmp.parent / f"motor-{secrets.token_hex(3)}.dbc"
dbc_file.write_text(make_testdata.DBC)
for f in sorted(tmp.iterdir()):
    t_up = time.perf_counter()
    s, run = upload(lead, p["id"], f, dbc_file if f.suffix in (".log", ".blf") else None)
    while (r := call(lead, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
        time.sleep(0.3)
    took = time.perf_counter() - t_up
    print(f"{f.suffix} upload {s} -> {r['status']} in {took:.1f}s: {len(r['channels'])} channels, "
          f"{r['sample_count']:,} samples, {r['duration_s']:.0f}s of data {r['error']}")
    cid = r["channels"][0]["id"]
    for t0, t1 in ((None, None), (100, 101), (300.5, 300.6)):
        q = f"/runs/{run['id']}/data?channels={cid}&max_points=1500" + (f"&t0={t0}&t1={t1}" if t0 else "")
        t_q = time.perf_counter()
        d = call(lead, "GET", q)[1]["channels"][cid]
        print(f"   zoom {t0 or 0}-{t1 or 'end'}s: {len(d['t'])} points in {(time.perf_counter() - t_q) * 1000:.0f} ms")
s, dup = upload(lead, p["id"], f)
print("re-upload same file:", s, "duplicate =", dup["duplicate"])
print("analyst reads run:", call(analyst, "GET", f"/runs/{run['id']}")[0])
