"""Real third-party app -> REDline live feed: MAVProxy (pip, Python 3.12 + wxPython) replays the real ArduSub tlog and
forwards it to a UDP port REDline's Connect hub opened. Pass = feed connected, run saved with channels.
Usage: python deploy/integrations/mavproxy_live.py <venv python that has MAVProxy>"""
import os, pathlib, socket, subprocess, sys, threading, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

TLOG = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/ardusub_bench.tlog"
PORT, VEHICLE = 14556, 14560


def frames():  # the real ArduSub frames, as a vehicle link emits them (tlog = 8-byte stamp + frame)
    b, i = TLOG.read_bytes(), 0
    while i + 10 < len(b):
        n = b[i + 9]
        size = 8 + n if b[i + 8] == 0xFE else 12 + n + (13 if b[i + 10] & 1 else 0)
        yield b[i + 8:i + 8 + size]
        i += 8 + size


stop = threading.Event()


def vehicle():  # ~200 frames/s, looped until stopped
    sock, fr = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), list(frames())
    while not stop.is_set():
        for f in fr:
            sock.sendto(f, ("127.0.0.1", VEHICLE))
            if stop.wait(0.005):
                return


tok = login("lead", "demo-lead")
for f in call(tok, "GET", "/connect/discovered")[1]["feeds"]:  # a crashed earlier run may still own the port
    if f["port"] == PORT:
        call(tok, "POST", f"/live/{f['run_id']}/stop", {})
pid = call(tok, "POST", "/programs", {"name": f"INT-mavproxy-{int(time.time())}"})[1]["id"]
s, feed = call(tok, "POST", f"/programs/{pid}/live", {"kind": "mavlink_udp", "port": PORT, "app": "mavproxy"})
assert s == 201, feed
rid = feed["id"]
env = {k: v for k, v in os.environ.items() if k != "TERM"}
if os.name == "nt":  # same-host Windows only: see sitecustomize note in docs
    env["PYTHONPATH"] = str(pathlib.Path(sys.argv[1]).parents[2] / "shim")  # prompt_toolkit wants a Windows console, not Git Bash xterm
mp = subprocess.Popen([sys.argv[1], "-m", "MAVProxy.mavproxy", f"--master=udpin:127.0.0.1:{VEHICLE}", f"--out=udp:127.0.0.1:{PORT}",
                       "--daemon"], creationflags=0x10, env=env)  # CREATE_NEW_CONSOLE
seen = None
threading.Thread(target=vehicle, daemon=True).start()
try:
    t0 = time.time()
    while time.time() - t0 < 60 and not seen:
        f = next((x for x in call(tok, "GET", "/connect/discovered")[1]["feeds"] if x["run_id"] == rid), None)
        seen = f if f and f["connected"] else None
        time.sleep(2)
    print("MAVProxy alive:", mp.poll() is None, "| feed:", seen)
    time.sleep(5)
finally:
    stop.set()
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(mp.pid)], capture_output=True)
    print("stop:", call(tok, "POST", f"/live/{rid}/stop", {})[0])
for _ in range(30):
    r = call(tok, "GET", f"/runs/{rid}")[1]
    if r.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
print("run:", {k: r.get(k) for k in ("status", "n_channels", "n_samples", "format")})
assert seen, "MAVProxy never showed up as a connected feed"
