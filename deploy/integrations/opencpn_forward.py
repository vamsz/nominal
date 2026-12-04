"""Real OpenCPN -> REDline: real NMEA 0183 receiver captures (gpsd test logs) go into OpenCPN on a UDP input; OpenCPN's
NMEA multiplexer relays them to a UDP output = the port REDline's Connect hub opened. Configured through opencpn.ini
(DataConnections, 5.14 format; backed up and restored). Pass = feed connects, run saves with position channels.
Usage: python deploy/integrations/opencpn_forward.py <opencpn.exe>"""
import os, pathlib, shutil, socket, subprocess, sys, threading, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

NMEA = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/nmea_hemisphere_compass.nmea"
INI = pathlib.Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "opencpn" / "opencpn.ini"
IN_PORT, OUT_PORT = 10130, 10112


def conn(addr: str, port: int, io: int, comment: str) -> str:
    """ConnectionParams::Serialize (24 fields): network, UDP, NMEA 0183, io 1=input 2=output, empty blacklists."""
    return f"1;1;{addr};{port};0;;4800;1;{io};1;;1;;0;0;0;0;1;{comment};0;;0;0;"


stop = threading.Event()


def receiver():  # the real captures, one sentence per datagram, looped
    lines = [ln for ln in NMEA.read_bytes().splitlines() if ln[:1] in (b"$", b"!")]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    while not stop.is_set():
        for ln in lines:
            sock.sendto(ln + b"\r\n", ("127.0.0.1", IN_PORT))
            if stop.wait(0.02):
                return


tok = login("lead", "demo-lead")
for f in call(tok, "GET", "/connect/discovered")[1]["feeds"]:
    if f["port"] == OUT_PORT:
        call(tok, "POST", f"/live/{f['run_id']}/stop", {})
pid = call(tok, "POST", "/programs", {"name": f"INT-opencpn-{int(time.time())}"})[1]["id"]
s, feed = call(tok, "POST", f"/programs/{pid}/live", {"kind": "nmea_udp", "port": OUT_PORT, "app": "opencpn"})
assert s == 201, feed
rid = feed["id"]
backup = INI.with_suffix(".ini.redline-backup") if INI.exists() else None
if backup:
    shutil.copy2(INI, backup)
INI.parent.mkdir(parents=True, exist_ok=True)
INI.write_text("[Settings]\nConfigVersionString=Version 5.14.2\nShowStatusBar=1\n\n[Settings/NMEADataSource]\n"
               f"DataConnections={conn('0.0.0.0', IN_PORT, 1, 'vessel')}|{conn('127.0.0.1', OUT_PORT, 2, 'REDline')}\n",
               encoding="utf-8")
ocpn = subprocess.Popen([sys.argv[1]])
seen = None
try:
    time.sleep(20)  # charts, plugins, connections
    ns = subprocess.run(["netstat", "-ano", "-p", "UDP"], capture_output=True, text=True).stdout
    print("OpenCPN UDP sockets:", [ln.split()[1] for ln in ns.splitlines() if ln.strip().endswith(f" {ocpn.pid}")])
    threading.Thread(target=receiver, daemon=True).start()
    t0 = time.time()
    while time.time() - t0 < 60 and not seen:
        f = next((x for x in call(tok, "GET", "/connect/discovered")[1]["feeds"] if x["run_id"] == rid), None)
        seen = f if f and f["connected"] else None
        time.sleep(2)
    print("OpenCPN alive:", ocpn.poll() is None, "| feed:", seen)
    time.sleep(25)  # the capture's first half has no GPS fix: stream a full pass
finally:
    stop.set()
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(ocpn.pid)], capture_output=True)
    ocpn.wait(30)
    time.sleep(3)  # OpenCPN may still flush its ini: restore after it is gone
    if backup:
        shutil.copy2(backup, INI)
        backup.unlink()
    else:
        INI.unlink(missing_ok=True)
    print("stop:", call(tok, "POST", f"/live/{rid}/stop", {})[0])
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
names = [c["name"] for c in run.get("channels", [])]
print("run:", run.get("status"), "| channels:", names)
assert seen and run["status"] == "ready" and "GGA.lat" in names, "OpenCPN relay never reached REDline"
