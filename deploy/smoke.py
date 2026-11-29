"""Real browser-style PKCE login against Keycloak, then drive the API through the web proxy."""
import base64, hashlib, html, http.cookiejar, json, re, secrets, sys, urllib.parse, urllib.request

KC = "http://localhost:8080/realms/pariksha/protocol/openid-connect"
APP = "http://localhost:3000"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def login(user, pw):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"client_id": "pariksha-web", "redirect_uri": APP + "/", "response_type": "code",
                                "scope": "openid profile email", "code_challenge": challenge,
                                "code_challenge_method": "S256", "state": "x"})
    page = op.open(f"{KC}/auth?{q}").read().decode()
    for c in jar: c.secure = False  # browsers treat localhost as secure; urllib does not
    action = html.unescape(re.search(r'action="([^"]+)"', page).group(1))
    try:
        op.open(action, urllib.parse.urlencode({"username": user, "password": pw}).encode())
        sys.exit("login did not redirect")
    except urllib.error.HTTPError as e:
        loc = e.headers["location"]
    code = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["code"][0]
    tok = json.load(op.open(f"{KC}/token", urllib.parse.urlencode({
        "grant_type": "authorization_code", "client_id": "pariksha-web", "code": code,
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
