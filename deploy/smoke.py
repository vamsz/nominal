"""Real browser-style PKCE login against Keycloak, then drive the API through the web proxy."""
import json, secrets, urllib.error, urllib.request

from kc import APP, KC, call, login  # noqa: F401

admin, lead, analyst = login("admin", "demo-admin"), login("lead", "demo-lead"), login("analyst", "demo-analyst")
for t in (admin, lead, analyst):
    assert call(t, "POST", "/me/login")[0] == 204
print("me(lead):", call(lead, "GET", "/me"))

name = "E2E-" + secrets.token_hex(3)
s, p = call(lead, "POST", "/programs", {"name": name, "description": "end-to-end check"})
print("create program:", s, p["name"] if s == 201 else p)
assert s == 201, p
s, m = call(lead, "POST", f"/programs/{p['id']}/members", {"email": "analyst@demo.in", "role": "analyst"})
print("add member:", s, m)
assert s in (200, 201), m
assert name in [x["name"] for x in call(analyst, "GET", "/programs")[1]], "analyst must see the program"
assert call(analyst, "POST", "/programs", {"name": "nope"})[0] == 403
assert call(lead, "GET", "/audit")[0] == 403
audit = call(admin, "GET", "/audit")[1]
assert {"program.create", "program.member.set"} <= {a["action"] for a in audit[:20]}, "writes must be audited"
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


real = pathlib.Path(__file__).resolve().parents[1] / "testdata" / "real"  # genuine recordings only (fetch_real.py)
dbc = real / "j1939_demo.dbc"
for f, dbc_f in [(f, None) for f in sorted(real.glob("*.ulg"))] + [(real / "ardusub_bench.tlog", None),
                                                               (real / "kenworth_t660_drive.log", dbc),
                                                               (real / "kenworth_t660_60s.blf", dbc),
                                                               (real / "sample_imu.csv", None)]:
    t_up = time.perf_counter()
    s, run = upload(lead, p["id"], f, dbc_f)
    while (r := call(lead, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
        time.sleep(0.3)
    took = time.perf_counter() - t_up
    print(f"{f.name} upload {s} -> {r['status']} in {took:.1f}s: {len(r['channels'])} channels, "
          f"{r['sample_count']:,} samples, {r['duration_s']:.0f}s of data {r['error']}")
    assert r["status"] == "ready", (f.name, r["error"])
    cid = r["channels"][0]["id"]
    dur = r["duration_s"]
    for t0, t1 in ((None, None), (dur * 0.3, dur * 0.3 + 1), (dur * 0.5, dur * 0.5 + 0.1)):
        q = f"/runs/{run['id']}/data?channels={cid}&max_points=1500" + (f"&t0={t0}&t1={t1}" if t0 else "")
        t_q = time.perf_counter()
        d = call(lead, "GET", q)[1]["channels"][cid]
        print(f"   zoom {t0 or 0:.1f}-{t1 or dur:.1f}s: {len(d['t'])} points in {(time.perf_counter() - t_q) * 1000:.0f} ms")
truck_run = next(x for x in call(lead, "GET", f"/programs/{p['id']}/runs")[1] if x["filename"] == "kenworth_t660_drive.log")
w = call(lead, "GET", f"/runs/{truck_run['id']}/watch?at_s=60")[1]["findings"]
print("AI watch on real truck @60 s (ClickHouse):", [f["text"] for f in w])
assert w and w[0]["channel"] == "CCVS1.WheelBasedVehicleSpeed" and (w[0]["before"], w[0]["after"]) == (7.8515625, 33.8046875)  # same as the numpy reference
s, dup = upload(lead, p["id"], f, dbc_f)
print("re-upload same file:", s, "duplicate =", dup["duplicate"])
assert dup["duplicate"]
assert call(analyst, "GET", f"/runs/{run['id']}")[0] == 200
print("smoke OK")
