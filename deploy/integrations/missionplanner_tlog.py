"""Real Mission Planner -> REDline: a real ArduPlane flight's MAVLink frames (UnATRaP tlog) go to Mission Planner on a
UDP link (as the aircraft's radio would). Mission Planner connects by itself (its AutoConnect list, set in config.xml,
backed up and restored) and records its own .tlog, which is what a range team brings home. That tlog is uploaded to
REDline: pass = it parses, the flight is on the map, and position matches the source frame for frame.
Usage: python deploy/integrations/missionplanner_tlog.py <MissionPlanner.exe>"""
import json, os, pathlib, re, shutil, socket, subprocess, sys, threading, time

from pymavlink import mavutil

ROOT = pathlib.Path(__file__).resolve().parents[2]
TLOG = ROOT / "testdata/real/ardupilot_plane_20170710.tlog"
DOCS = pathlib.Path(os.environ.get("MP_DOCS", pathlib.Path.home() / "OneDrive/Documents")) / "Mission Planner"
CFG, PORT = DOCS / "config.xml", 14620  # outside REDline's 14550-14559 hub range


def frames():
    b, i = TLOG.read_bytes(), 0
    while i + 10 < len(b):
        n = b[i + 9]
        size = 8 + n if b[i + 8] == 0xFE else 12 + n + (13 if b[i + 10] & 1 else 0)
        yield b[i + 8:i + 8 + size]
        i += 8 + size


def lat_lon(path) -> list[tuple[int, int]]:
    m, out = mavutil.mavlink_connection(str(path)), []
    while (msg := m.recv_match(type="GLOBAL_POSITION_INT")) is not None:
        out.append((msg.lat, msg.lon))
    m.close()
    return out


stop = threading.Event()


def aircraft():
    sock, fr = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), list(frames())
    for i, f in enumerate(fr):  # one pass, paced in bursts (Windows sleeps are >= 15 ms)
        sock.sendto(f, ("127.0.0.1", PORT))
        if i % 10 == 0 and stop.wait(0.001):
            return
    stop.set()


backup = CFG.with_suffix(".xml.redline-backup")
shutil.copy2(CFG, backup)
xml = CFG.read_text(encoding="utf-8")
link = [{"Label": "REDline test aircraft", "Enabled": True, "Port": PORT, "Protocol": "Udp", "Format": "MAVLink",
         "Direction": "Inbound", "ConfigString": ""}]
CFG.write_text(re.sub(r"<AutoConnect>.*?</AutoConnect>", lambda _: f"<AutoConnect>{json.dumps(link)}</AutoConnect>", xml,
                      flags=re.S), encoding="utf-8")
before = set((DOCS / "logs").rglob("*.tlog"))
mp = subprocess.Popen([sys.argv[1]])
try:
    time.sleep(40)  # start-up, then AutoConnect opens the UDP link
    ns = subprocess.run(["netstat", "-ano", "-p", "UDP"], capture_output=True, text=True).stdout
    assert f"0.0.0.0:{PORT}" in ns, "Mission Planner did not open its AutoConnect UDP port"
    t = threading.Thread(target=aircraft)
    t.start()
    t.join(600)
    time.sleep(5)
finally:
    stop.set()
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(mp.pid)], capture_output=True)
    mp.wait(30)
    time.sleep(3)
    shutil.copy2(backup, CFG)  # the user's own Mission Planner settings back
    backup.unlink()
new = sorted(set((DOCS / "logs").rglob("*.tlog")) - before, key=lambda p: p.stat().st_size)
assert new, "Mission Planner recorded no tlog"
rec = new[-1]
print("Mission Planner recorded:", rec, rec.stat().st_size, "bytes")
src, got = lat_lon(TLOG), lat_lon(rec)
print(f"GLOBAL_POSITION_INT: source {len(src)}, Mission Planner {len(got)}")
it = iter(src)  # UDP may drop a packet; what arrives must be the source's own positions, in order, unaltered
assert len(got) > 0.95 * len(src) and all(p in it for p in got), "positions changed on the way through"
out = subprocess.run([sys.executable, str(ROOT / "deploy/integrations/upload_file.py"), str(rec), "INT-missionplanner"],
                     capture_output=True, text=True).stdout
print(out)
assert ": ready in" in out and "map track" in out and "none" not in out.split("map track")[1], "REDline did not take MP's tlog"
