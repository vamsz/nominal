"""Upload any file to a fresh program through the real API and report what REDline made of it.
Usage: python deploy/integrations/upload_file.py <file> [program-name]"""
import json, pathlib, secrets, sys, time, urllib.error, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import APP, call, login  # noqa: E402

path = pathlib.Path(sys.argv[1])
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": (sys.argv[2] if len(sys.argv) > 2 else f"INT-{path.stem}") + f"-{int(time.time())}"})[1]["id"]
b = secrets.token_hex(12)
body = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{b}--\r\n".encode()
req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
    "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={b}"})
t0 = time.time()
try:
    with urllib.request.urlopen(req, timeout=600) as r:
        rid = json.load(r)["id"]
except urllib.error.HTTPError as e:
    sys.exit(f"upload rejected {e.code}: {e.read().decode()[:300]}")
while (run := call(tok, "GET", f"/runs/{rid}")[1])["status"] in ("queued", "parsing"):
    time.sleep(0.5)
print(f"{path.name}: {run['status']} in {time.time() - t0:.1f}s | format={run.get('format')} | channels={len(run['channels'])} | "
      f"samples={run.get('sample_count'):,} | duration={run.get('duration_s')}s | error={run.get('error')}")
for c in run["channels"][:12]:
    print(f"   {c['name']:<28} n={c['sample_count']:<8} min={c['v_min']:.6g} max={c['v_max']:.6g} unit={c['unit']!r}")
tr = call(tok, "GET", f"/runs/{rid}/tracks")[1]
if isinstance(tr, dict) and tr.get("tracks"):
    for t in tr["tracks"][:3]:
        print(f"   map track {t.get('name') or t.get('source')}: {len(t['lat'])} points, lat {min(t['lat']):.5f}..{max(t['lat']):.5f}, lon {min(t['lon']):.5f}..{max(t['lon']):.5f}")
else:
    print("   map track: none")
