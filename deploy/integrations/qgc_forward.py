"""Real QGroundControl -> REDline: the real ArduSub frames go to QGC on a UDP link (as a vehicle's radio would), QGC's
own "MAVLink forwarding" sends them on to a port REDline's Connect hub opened. Configured through QGC's settings file
(backed up and restored), so no clicks. Pass = QGC is up, the feed connects, the run saves with channels.
Usage: python deploy/integrations/qgc_forward.py <QGroundControl.exe>"""
import configparser, os, pathlib, shutil, socket, subprocess, sys, threading, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

TLOG = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/ardusub_bench.tlog"
INI = pathlib.Path(os.environ["APPDATA"]) / "QGroundControl" / "QGroundControl.ini"
QGC_PORT, FWD_PORT = 14600, 14558


def frames():
    b, i = TLOG.read_bytes(), 0
    while i + 10 < len(b):
        n = b[i + 9]
        size = 8 + n if b[i + 8] == 0xFE else 12 + n + (13 if b[i + 10] & 1 else 0)
        yield b[i + 8:i + 8 + size]
        i += 8 + size


def configure():
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str  # QGC keys are case-sensitive
    cfg.read(INI, encoding="utf-8")
    cfg["AutoConnect"] = {"autoConnectUDP": "false", "autoConnectPixhawk": "false", "autoConnectSiKRadio": "false"}
    fwd = {"forwardMavlink": "true", "forwardMavlinkHostName": f"127.0.0.1:{FWD_PORT}"}
    cfg["Mavlink"] = fwd
    cfg["General"].update(fwd)  # QGC 4.x keeps these in the app group
    cfg["LinkConfigurations"] = {"count": "1", "Link0\\name": "REDline test vehicle", "Link0\\type": "1",
                                 "Link0\\auto": "true", "Link0\\port": str(QGC_PORT), "Link0\\hostCount": "0"}
    with open(INI, "w", encoding="utf-8") as f:
        cfg.write(f, space_around_delimiters=False)


stop = threading.Event()


def vehicle():
    sock, fr = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), list(frames())
    while not stop.is_set():
        for f in fr:
            sock.sendto(f, ("127.0.0.1", QGC_PORT))
            if stop.wait(0.005):
                return


tok = login("lead", "demo-lead")
for f in call(tok, "GET", "/connect/discovered")[1]["feeds"]:
    if f["port"] == FWD_PORT:
        call(tok, "POST", f"/live/{f['run_id']}/stop", {})
pid = call(tok, "POST", "/programs", {"name": f"INT-qgc-{int(time.time())}"})[1]["id"]
s, feed = call(tok, "POST", f"/programs/{pid}/live", {"kind": "mavlink_udp", "port": FWD_PORT, "app": "qgc"})
assert s == 201, feed
rid, backup = feed["id"], INI.with_suffix(".ini.redline-backup")
shutil.copy2(INI, backup)
configure()
qgc = subprocess.Popen([sys.argv[1]])
seen = None
try:
    time.sleep(15)  # QGC start-up (map, settings, links)
    ns = subprocess.run(["netstat", "-ano", "-p", "UDP"], capture_output=True, text=True).stdout
    print("QGC UDP sockets:", [ln.split()[1] for ln in ns.splitlines() if ln.strip().endswith(f" {qgc.pid}")])
    threading.Thread(target=vehicle, daemon=True).start()
    t0 = time.time()
    while time.time() - t0 < 60 and not seen:
        f = next((x for x in call(tok, "GET", "/connect/discovered")[1]["feeds"] if x["run_id"] == rid), None)
        seen = f if f and f["connected"] else None
        time.sleep(2)
    print("QGC alive:", qgc.poll() is None, "| feed:", seen)
    time.sleep(5)
finally:
    stop.set()
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(qgc.pid)], capture_output=True)
    time.sleep(2)
    shutil.copy2(backup, INI)  # the user's own QGC settings back
    backup.unlink()
    print("stop:", call(tok, "POST", f"/live/{rid}/stop", {})[0])
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
print("run:", run.get("status"), "| channels:", len(run.get("channels", [])), "| samples:", run.get("sample_count"))
assert seen and run["status"] == "ready" and run["channels"], "QGroundControl forwarding never reached REDline"
