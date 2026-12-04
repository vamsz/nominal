"""Real Signal K server -> REDline. signalk-server (running, UDP NMEA input on 10140, TCP delta stream on 8375) gets
real NMEA 0183 receiver captures; REDline's live feed `signalk_tcp` subscribes to the server like any Signal K
client (OpenPlotter, Cerbo GX). Pass = the run saves with Signal K paths in SI units and the vessel on the map.
Usage: python deploy/integrations/signalk_feed.py   (start the server first, see PROGRESS.md)"""
import pathlib, socket, sys, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

REAL = pathlib.Path(__file__).resolve().parents[2] / "testdata/real"
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-signalk-{int(time.time())}"})[1]["id"]
s, feed = call(tok, "POST", f"/programs/{pid}/live",
               {"kind": "signalk_tcp", "host": "host.docker.internal", "port": 8375, "app": "signalk"})
assert s == 201, feed
rid = feed["id"]
time.sleep(4)  # the live agent picks the feed up and subscribes
tx, n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0
for f in ("nmea_furuno_gnss.nmea", "nmea_hemisphere_compass.nmea", "nmea_sounder_dbt.nmea"):
    for ln in (REAL / f).read_bytes().splitlines():
        if ln[:1] in (b"$", b"!"):
            tx.sendto(ln + b"\r\n", ("127.0.0.1", 10140))
            n += 1
            time.sleep(0.003)
time.sleep(3)
call(tok, "POST", f"/live/{rid}/stop", {})
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
ch = {c["name"]: c for c in run.get("channels", [])}
tracks = call(tok, "GET", f"/runs/{rid}/tracks")[1]["tracks"]
print(f"sent {n} NMEA sentences | run {run['status']} | {len(ch)} channels")
for k in ("navigation.speedOverGround", "environment.depth.belowTransducer", "navigation.courseOverGroundTrue"):
    if k in ch:
        print(f"  {k}: {ch[k]['sample_count']} samples, {ch[k]['v_min']:.3f}..{ch[k]['v_max']:.3f} {ch[k]['unit']}")
for t in tracks:
    print(f"  track {t['name']} ({t['kind']}): {len(t['lat'])} pts, lat {min(t['lat']):.4f}..{max(t['lat']):.4f}")
assert run["status"] == "ready" and "navigation.position.latitude" in ch and any(t["kind"] == "vehicle" for t in tracks)
print("Signal K: all checks passed")
