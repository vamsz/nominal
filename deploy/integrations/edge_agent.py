"""Edge agent (Rust, redline-edge image) on real files over a bad link. Pass =
1. offline: the API is unreachable -> files wait in the outbox, nothing lost;
2. link cut mid-upload (agent killed): the next pass resumes from the chunks already on the server;
3. bandwidth cap: the upload never beats --max-kbps;
4. MAVLink UDP capture: a real ArduSub stream becomes a .tlog that syncs and parses;
every synced run is byte-identical (SHA-256) to the source file.
Usage: python deploy/integrations/edge_agent.py <big real file> <work dir>"""
import hashlib, json, pathlib, shutil, socket, subprocess, sys, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BIG, WORK = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
API = "http://host.docker.internal:3000/api"
shutil.rmtree(WORK, ignore_errors=True)
store, watch = WORK / "store", WORK / "watch"
watch.mkdir(parents=True)


def agent(*args, name="redline-edge-test", detach=False, net_api=API, ports=()):
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    cmd = ["docker", "run", "--name", name, "--user", "0", "-v", f"{store}:/store", "-v", f"{watch}:/watch"]
    for p in ports:
        cmd += ["-p", p]
    cmd += ["-d"] if detach else ["--rm"]
    cmd += ["redline-edge", *args]
    cmd = [c.replace("{api}", net_api) for c in cmd]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=900)


def events(out: str) -> list[dict]:
    return [json.loads(ln) for ln in out.splitlines() if ln.startswith("{")]


tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-edge-{int(time.time())}"})[1]["id"]
ident = json.loads(agent("id", "--store", "/store").stdout)
s, dev = call(tok, "POST", f"/programs/{pid}/devices", {"name": "range box 1", "public_key": ident["public_key"]})
assert s == 201, dev
print("device", ident["device_id"], "registered")

# 1. offline: a dead API address. The file must be spooled and kept.
shutil.copy2(BIG, watch / BIG.name)
time.sleep(3)  # settle: the watcher only takes files that stopped changing
ev = events(agent("run", "--api", "http://10.255.255.1:9/api", "--store", "/store", "--watch", "/watch", "--once").stdout)
assert any(e["event"] == "offline" for e in ev) and list((store / "outbox").iterdir()), ev
print("1 offline: kept in outbox ->", [p.name for p in (store / "outbox").iterdir()])

# 2+3. capped link, agent killed mid-upload, then resumed
cap = 40_000  # kbit/s
agent("run", "--api", "{api}", "--store", "/store", "--once", "--max-kbps", str(cap), "--chunk-kib", "1024", detach=True)
time.sleep(8)
subprocess.run(["docker", "kill", "redline-edge-test"], capture_output=True)
first = events(subprocess.run(["docker", "logs", "redline-edge-test"], capture_output=True, text=True).stdout)
done1 = max(e["detail"]["chunk"] for e in first if e["event"] == "chunk")
subprocess.run(["docker", "rm", "-f", "redline-edge-test"], capture_output=True)
t0 = time.time()
ev = events(agent("run", "--api", "{api}", "--store", "/store", "--once", "--max-kbps", str(cap)).stdout)
dt = time.time() - t0
chunks = [e["detail"]["chunk"] for e in ev if e["event"] == "chunk"]
total = next(e["detail"]["of"] for e in ev if e["event"] == "chunk")
synced = [e for e in ev if e["event"] == "synced"]
assert synced and chunks and min(chunks) > 1, ev[-3:]
sent_mb = len(chunks) * 1.048576
print(f"2 link cut after {done1}/{total} chunks; resumed at chunk {min(chunks)}, sent {len(chunks)} more")
print(f"3 bandwidth: {sent_mb * 8 / dt:.1f} Mbit/s with cap {cap / 1000:.0f} Mbit/s")
assert sent_mb * 8 / dt <= cap / 1000 * 1.05
rid = synced[0]["detail"]["run_id"]
for _ in range(120):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run["status"] in ("ready", "failed"):
        break
    time.sleep(2)
assert run["status"] == "ready" and run["sha256"] == hashlib.sha256(BIG.read_bytes()).hexdigest(), run.get("error")
print(f"  run ready: {len(run['channels'])} channels, sha256 identical to the source")

# 4. MAVLink UDP capture -> .tlog -> sync
agent("run", "--api", "{api}", "--store", "/store", "--udp", "0.0.0.0:14570", "--rotate", "8", "--interval", "3",
      detach=True, ports=["14570:14570/udp"])
time.sleep(3)
b, i, sock, n = (ROOT / "testdata/real/ardusub_bench.tlog").read_bytes(), 0, socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0
while i + 10 < len(b):  # the real frames, one datagram each, as a vehicle radio sends them
    size = 8 + b[i + 9] if b[i + 8] == 0xFE else 12 + b[i + 9] + (13 if b[i + 10] & 1 else 0)
    sock.sendto(b[i + 8:i + 8 + size], ("127.0.0.1", 14570))
    i, n = i + 8 + size, n + 1
    if n % 20 == 0:
        time.sleep(0.005)
time.sleep(25)  # rotate + next sync pass
logs = events(subprocess.run(["docker", "logs", "redline-edge-test"], capture_output=True, text=True).stdout)
subprocess.run(["docker", "rm", "-f", "redline-edge-test"], capture_output=True)
tl = [e for e in logs if e["event"] == "synced" and e["detail"]["file"].endswith(".tlog")]
assert tl, logs[-5:]
for _ in range(60):
    run = call(tok, "GET", f"/runs/{tl[0]['detail']['run_id']}")[1]
    if run["status"] in ("ready", "failed"):
        break
    time.sleep(2)
print(f"4 UDP capture: sent {n} frames -> {tl[0]['detail']['file']} -> {run['status']}, {len(run['channels'])} channels")
assert run["status"] == "ready" and run["channels"]
print("edge agent: all checks passed")
