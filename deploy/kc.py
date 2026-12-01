"""Shared by smoke / loadtest / restore drill: real browser-style PKCE login against Keycloak + API calls through
the web proxy (exactly the path a user takes; no test-only backdoor)."""
import base64, hashlib, html, http.cookiejar, json, os, re, secrets, sys, urllib.parse, urllib.request

APP = os.environ.get("REDLINE_URL", "http://localhost:3000")  # https://site:3443 for a TLS install (SSL_CERT_FILE)
KC = APP + "/realms/redline/protocol/openid-connect"  # sign-in is served on the app origin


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
            if loc.startswith(APP + "/?"):  # the app callback; Keycloak itself is on the same origin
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
