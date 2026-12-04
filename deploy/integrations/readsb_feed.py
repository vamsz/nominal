"""Real ADS-B decoder -> REDline. readsb (wiedehopf, the decoder behind most ADS-B receivers) gets real recorded
Mode S messages (pyModeS sample, Delft 2016-03-14) on its raw input port 30001, decodes them (CPR positions, altitude,
velocity) and serves SBS/BaseStation on 30003. REDline's live feed `sbs_tcp` connects to that port, as it would to a
receiver at the range. Without a REDline feed (--capture FILE) it only records readsb's SBS output.
Usage: python deploy/integrations/readsb_feed.py [--capture out.sbs] [--speed 5]
Needs: docker image redline-test/readsb (built from wiedehopf/readsb, see PROGRESS.md)."""
import argparse, csv, pathlib, socket, subprocess, sys, threading, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
MSGS = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/adsb_pymodes_delft.csv"

ap = argparse.ArgumentParser()
ap.add_argument("--capture")
ap.add_argument("--speed", type=float, default=5)
a = ap.parse_args()

name = "redline-readsb"
subprocess.run(["docker", "rm", "-f", name], capture_output=True)
subprocess.run(["docker", "run", "-d", "--name", name, "-p", "30001:30001", "-p", "30003:30003", "redline-test/readsb",
                "readsb", "--net-only", "--net-ri-port", "30001", "--net-sbs-port", "30003", "--quiet"], check=True)
time.sleep(2)
rows = [(int(r[0]), r[1]) for r in csv.reader(MSGS.open())]
out, stop = [], threading.Event()


def capture():
    s = socket.create_connection(("127.0.0.1", 30003))
    s.settimeout(0.5)
    buf = b""
    while not stop.is_set():
        try:
            buf += s.recv(65536)
        except TimeoutError:
            continue
    out.append(buf)


rid = tok = None
if a.capture:
    threading.Thread(target=capture, daemon=True).start()
else:
    from kc import call, login

    tok = login("lead", "demo-lead")
    pid = call(tok, "POST", "/programs", {"name": f"INT-readsb-{int(time.time())}"})[1]["id"]
    s, feed = call(tok, "POST", f"/programs/{pid}/live",
                   {"kind": "sbs_tcp", "host": "host.docker.internal", "port": 30003, "app": "readsb"})
    assert s == 201, feed
    rid = feed["id"]
time.sleep(1)
raw = socket.create_connection(("127.0.0.1", 30001))
t0, w0 = rows[0][0], time.time()
for t, hexmsg in rows:  # the recording's own timing, sped up (readsb pairs CPR frames by arrival time)
    while (time.time() - w0) * a.speed < t - t0:
        time.sleep(0.02)
    raw.sendall(f"*{hexmsg};\n".encode())
time.sleep(3)
stop.set()
time.sleep(1)
subprocess.run(["docker", "rm", "-f", name], capture_output=True)
if a.capture:
    pathlib.Path(a.capture).write_bytes(b"".join(out))
    print("captured", len(b"".join(out).splitlines()), "SBS lines")
    sys.exit()
call(tok, "POST", f"/live/{rid}/stop", {})
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
tracks = call(tok, "GET", f"/runs/{rid}/tracks")[1]["tracks"]
print("run:", run["status"], "| channels:", [c["name"] for c in run["channels"]])
for tr in tracks:
    print(f"track {tr['name']} ({tr['kind']}): {len(tr['lat'])} pts, lat {min(tr['lat']):.4f}..{max(tr['lat']):.4f}, "
          f"lon {min(tr['lon']):.4f}..{max(tr['lon']):.4f}, alt {min(tr['alt']):.0f}..{max(tr['alt']):.0f} m")
assert run["status"] == "ready" and any(t["kind"] == "aircraft" for t in tracks), "readsb -> REDline failed"
