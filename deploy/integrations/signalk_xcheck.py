"""Independent decode cross-check: Signal K's own NMEA 0183 parser (npm `signalk-server`, bin nmea0183-signalk) vs
REDline's ingest of the same real receiver captures. Compares every value Signal K emits for position and depth.
Usage: python deploy/integrations/signalk_xcheck.py <path to nmea0183-signalk(.cmd)>"""
import json, pathlib, secrets, subprocess, sys, time, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import APP, call, login  # noqa: E402

REAL = pathlib.Path(__file__).resolve().parents[2] / "testdata/real"
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-signalk-{int(time.time())}"})[1]["id"]


def upload(path):
    b = secrets.token_hex(12)
    body = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
        "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req) as r:
        rid = json.load(r)["id"]
    while (run := call(tok, "GET", f"/runs/{rid}")[1])["status"] in ("queued", "parsing"):
        time.sleep(0.5)
    return run


def series(run, name):
    ch = next((c for c in run["channels"] if c["name"].lower() == name.lower()), None)
    if not ch:
        return None
    d = call(tok, "GET", f"/runs/{run['id']}/data?channels={ch['id']}&max_points=5000")[1]["channels"][ch["id"]]
    return d["max"]  # below max_points every bucket is one raw sample (min == max)


def signalk(path):
    out = subprocess.run([sys.argv[1]], stdin=open(path, "rb"), capture_output=True, text=True, shell=True).stdout
    vals: dict[str, list] = {}
    for line in out.splitlines():
        for u in json.loads(line)["updates"]:
            for v in u.get("values", []):
                x = v["value"]
                if isinstance(x, dict):
                    for k, y in x.items():
                        vals.setdefault(f"{v['path']}.{k}", []).append(y)
                else:
                    vals.setdefault(v["path"], []).append(x)
    return vals


for fn in ("nmea_sounder_dbt.nmea", "nmea_furuno_gnss.nmea", "nmea_hemisphere_compass.nmea"):
    run, sk = upload(REAL / fn), signalk(REAL / fn)
    print(f"\n{fn}: REDline status={run['status']} channels={len(run['channels'])}")
    print("  REDline channels:", [c["name"] for c in run["channels"]][:14])
    for path in ("navigation.position.latitude", "navigation.position.longitude", "environment.depth.belowTransducer",
                 "navigation.speedOverGround", "navigation.gnss.satellites"):
        if path in sk:
            print(f"  Signal K {path}: n={len(sk[path])} first={sk[path][0]} last={sk[path][-1]}")
    # every REDline value must be one Signal K decoded from the same sentences (tolerance 1e-7; kn -> m/s for speed)
    pairs = [("lat", "navigation.position.latitude", 1), ("lon", "navigation.position.longitude", 1),
             ("depth_m", "environment.depth.belowTransducer", 1), ("sog_kn", "navigation.speedOverGround", 0.514444)]
    for ch in run["channels"]:
        for suffix, path, k in pairs:
            if ch["name"].endswith("." + suffix) and path in sk:
                mine, ref = series(run, ch["name"]), sk[path]
                bad = [v for v in mine if not any(abs(v * k - r) < 1e-6 for r in ref)]
                print(f"  {ch['name']}: {len(mine)} values, {len(bad)} NOT found in Signal K decode" + (f" e.g. {bad[:3]}" if bad else ""))
