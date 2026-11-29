"""Seed a realistic demo workspace through the public API (same path a customer's data takes).

    api/.venv/Scripts/python deploy/seed_demo.py <username> <password>

Creates programs, assets, and uploads generated flight + static-fire logs, tagged and linked to assets.
Safe to re-run: existing programs/assets are reused and identical files dedupe to the same run.
"""

import base64
import hashlib
import html
import http.cookiejar
import json
import pathlib
import re
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "testdata"))
import make_testdata  # noqa: E402

KC = "http://localhost:8080/realms/redline/protocol/openid-connect"
APP = "http://localhost:3000"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def login(user: str, pw: str) -> str:
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"client_id": "redline-web", "redirect_uri": APP + "/", "response_type": "code",
                                "scope": "openid", "code_challenge": challenge, "code_challenge_method": "S256"})
    page = op.open(f"{KC}/auth?{q}").read().decode()
    for c in jar:
        c.secure = False
    action = html.unescape(re.search(r'action="([^"]+)"', page).group(1))
    try:
        op.open(action, urllib.parse.urlencode({"username": user, "password": pw}).encode())
        sys.exit("login failed")
    except urllib.error.HTTPError as e:
        code = urllib.parse.parse_qs(urllib.parse.urlparse(e.headers["location"]).query)["code"][0]
    tok = json.load(op.open(f"{KC}/token", urllib.parse.urlencode({
        "grant_type": "authorization_code", "client_id": "redline-web", "code": code,
        "redirect_uri": APP + "/", "code_verifier": verifier}).encode()))
    return tok["access_token"]


def call(tok, method, path, body=None):
    req = urllib.request.Request(APP + "/api" + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"authorization": f"Bearer {tok}", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or "null")


def upload(tok, pid, path, dbc=None):
    b = secrets.token_hex(12)
    parts = [("file", path)] + ([("dbc", dbc)] if dbc else [])
    body = b"".join(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{f.name}\"\r\n\r\n".encode()
                    + f.read_bytes() + b"\r\n" for k, f in parts) + f"--{b}--\r\n".encode()
    req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
        "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def program(tok, name, desc):
    existing = {p["name"]: p for p in call(tok, "GET", "/programs")[1]}
    return existing.get(name) or call(tok, "POST", "/programs", {"name": name, "description": desc})[1]


def asset(tok, name, kind, serial):
    existing = {a["name"]: a for a in call(tok, "GET", "/assets")[1]}
    return existing.get(name) or call(tok, "POST", "/assets", {"name": name, "kind": kind, "serial": serial})[1]


def main(user, pw):
    tok = login(user, pw)
    tmp = pathlib.Path(tempfile.mkdtemp())
    uas = program(tok, "UAS-7 Flight Test", "Quadrotor endurance and hover qualification, Chitradurga range")
    fire = program(tok, "HX-2 Static Fire", "Solid motor static fire campaign, test stand B")
    v1, v2 = asset(tok, "UAS-07", "vehicle", "SN-UAS-0007"), asset(tok, "UAS-09", "vehicle", "SN-UAS-0009")
    motor = asset(tok, "HX-2 Motor", "motor", "SN-HX2-0101")

    jobs = []
    for i, (veh, secs, tags) in enumerate([(v1, 120, ["hover"]), (v1, 240, ["endurance"]),
                                           (v2, 180, ["hover", "wind"]), (v1, 300, ["endurance", "night"])]):
        f = tmp / f"sortie-{i + 1:02d}.ulg"
        make_testdata.make_ulog(f, secs)
        jobs.append((uas["id"], f, None, veh["id"], tags, f"Sortie {i + 1}"))
    t = tmp / "gcs-sortie-01.tlog"
    make_testdata.make_tlog(t, 120)
    jobs.append((uas["id"], t, None, v1["id"], ["gcs"], "Sortie 1 GCS telemetry"))
    dbc = tmp / "hx2.dbc"
    dbc.write_text(make_testdata.DBC)
    for i, secs in enumerate((8, 10)):
        f = tmp / f"fire-{i + 1:02d}.{'blf' if i else 'log'}"
        (make_testdata.make_blf if i else make_testdata.make_candump)(f, secs)
        jobs.append((fire["id"], f, dbc, motor["id"], ["static-fire", "qual"], f"Static fire {i + 1}"))

    for pid, f, d, aid, tags, name in jobs:
        run = upload(tok, pid, f, d)
        while (r := call(tok, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
            time.sleep(0.3)
        call(tok, "PATCH", f"/runs/{run['id']}", {"asset_id": aid, "tags": tags, "name": name})
        print(f"  {name:<24} {r['status']:<6} {len(r.get('channels', [])):>3} channels  {r['sample_count']:>9,} samples")
    print("demo workspace ready:", APP)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
