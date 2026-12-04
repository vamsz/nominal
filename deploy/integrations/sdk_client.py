"""Python SDK as a separate client (installed with pip into a clean venv, run outside the repo) on real data:
upload a real ArduPlane flight, idempotent re-upload, data query, tags + search, a test plan whose limit the real
climb breaks, report, and a live push stream that survives a dead link (fallback file, then resend).
Usage: <clean venv python> deploy/integrations/sdk_client.py   (token from deploy/kc.py; the SDK's own login is the
browser device grant)"""
import os, pathlib, sys, tempfile, time

import redline

assert "site-packages" in redline.__file__, f"SDK must come from the pip install, not the repo: {redline.__file__}"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import login  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BIN = ROOT / "testdata/real/ardupilot_plane_20170710.bin"
IMU = ROOT / "testdata/real/sample_imu.csv"
c = redline.Client("http://localhost:3000/api", login("lead", "demo-lead"))
print("me:", c.me()["user"]["username"] if "user" in c.me() else c.me())
pid = c.create_program(f"INT-sdk-{int(time.time())}", "SDK client test")["id"]

run = c.upload(pid, BIN, name="UnATRaP sortie 13-18")
assert run["status"] == "ready" and len(run["channels"]) == 368, run.get("error")
assert c.upload(pid, BIN)["id"] == run["id"], "same bytes must give the same run"
alt = c.data(run["id"], ["GPS.Alt"], max_points=500)["GPS.Alt"]
ch = next(x for x in run["channels"] if x["name"] == "GPS.Alt")
assert max(alt["max"]) == ch["v_max"] and min(alt["min"]) == ch["v_min"]  # downsampling keeps the true extremes
print(f"upload: {len(run['channels'])} ch, idempotent, GPS.Alt {ch['v_min']:.1f}..{ch['v_max']:.1f} m via data()")

c.tag(run["id"], ["sdk-test", "climb"], notes="uploaded by the SDK")
hits = c.search("sdk-test")
assert any(h.get("id") == run["id"] for h in (hits if isinstance(hits, list) else hits.get("runs", []))), hits
print("tag + search: found")

plan = c.create_test_plan(pid, "Climb envelope")
tp = c.add_test_point(plan["id"], "TP-1", "Stay below 150 m GPS altitude",
                      [{"channel": "GPS.Alt", "kind": "max", "hi": 150}])
c.link_run(tp["id"], run["id"])
for _ in range(30):
    checks = c.checks(run["id"])
    res = checks if isinstance(checks, list) else checks.get("results", checks.get("checks", []))
    if res:
        break
    time.sleep(1)
print("checks:", [(r["test_point"], r["passed"], r["detail"]) for r in res])
assert [r["passed"] for r in res] == [False] and res[0]["observed"] == ch["v_max"], res  # the real climb passes 150 m
html = c.report(plan["id"])
assert "TP-1" in html and "GPS.Alt" in html
print("report: HTML", len(html), "chars")

feed = c.start_live(pid, "push", "SDK IMU stream")
rows = IMU.read_text().splitlines()
hdr = rows[0].split(",")
fb = pathlib.Path(tempfile.gettempdir()) / f"redline_unsent_{os.getpid()}.jsonl"
dead = redline.Client("http://127.0.0.1:9/api", c.token)  # the link is down
with dead.live_stream(feed["id"], fallback=str(fb)) as s:
    for r in rows[1:201]:
        v = r.split(",")
        for k in range(1, len(hdr)):
            s.enqueue(hdr[k], int(float(v[0]) * 1e9), float(v[k]))
assert fb.exists()
redline.LiveStream.resend(c, feed["id"], str(fb))  # link back: nothing lost
fb.unlink()
c.stop_live(feed["id"])
r2 = c.wait(feed["id"], 120)
n = {x["name"]: x["sample_count"] for x in r2["channels"]}
print("live push via fallback + resend:", n)
assert len(n) == len(hdr) - 1 and set(n.values()) == {200}
print("SDK client: all checks passed")
