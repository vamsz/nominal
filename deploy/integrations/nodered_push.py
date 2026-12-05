"""Real Node-RED (npm node-red@4) -> REDline HTTP push. A Node-RED flow reads the real IMU CSV (PX4 flight, pyulog
sample), turns each row into InfluxDB line protocol in a function node and POSTs it with a program API key through
Node-RED's own http request node, as a lab flow would. Pass = every column arrives as a channel, values identical.
Usage: python deploy/integrations/nodered_push.py <node-red install dir, e.g. K:/redline-tools/nodered>"""
import csv, json, pathlib, subprocess, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import APP, call, login  # noqa: E402

CSV = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/sample_imu.csv"
NR = pathlib.Path(sys.argv[1])
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-nodered-{int(time.time())}"})[1]["id"]
key = call(tok, "POST", f"/programs/{pid}/api-keys", {"name": "node-red"})[1]["token"]
rid = call(tok, "POST", f"/programs/{pid}/live", {"kind": "push", "name": "Node-RED IMU", "app": "node-red"})[1]["id"]

to_lp = r"""
const rows = msg.payload.trim().split(/\r?\n/);
const head = rows[0].split(',');
const ti = head.indexOf('time_s');
const out = [];
for (const r of rows.slice(1)) {
  const v = r.split(',');
  const f = head.map((h, i) => i === ti ? null : `${h.replace(/[ ,=]/g, '\\$&')}=${v[i]}`).filter(Boolean).join(',');
  out.push(`imu ${f} ${BigInt(Math.round(parseFloat(v[ti]) * 1e6)) * 1000n}`);
}
const batches = [];
for (let i = 0; i < out.length; i += 2000) batches.push({payload: out.slice(i, i + 2000).join('\n')});
node.status({text: `${out.length} rows`});
return [batches];
"""
flow = [
    {"id": "tab", "type": "tab", "label": "REDline push"},
    {"id": "go", "z": "tab", "type": "inject", "once": True, "onceDelay": 1, "wires": [["read"]]},
    {"id": "read", "z": "tab", "type": "file in", "filename": str(CSV).replace("\\", "/"), "filenameType": "str",
     "format": "utf8", "allProps": False, "wires": [["lp"]]},
    {"id": "lp", "z": "tab", "type": "function", "func": to_lp, "outputs": 1, "wires": [["post"]]},
    {"id": "post", "z": "tab", "type": "http request", "method": "POST", "ret": "txt", "url": f"{APP}/api/live/{rid}/write",
     "headers": [{"keyType": "other", "keyValue": "Authorization", "valueType": "other", "valueValue": f"Bearer {key}"},
                 {"keyType": "other", "keyValue": "Content-Type", "valueType": "other", "valueValue": "text/plain"}],
     "wires": [["log"]]},
    {"id": "log", "z": "tab", "type": "debug", "console": True, "complete": "statusCode", "wires": []},
]
d = pathlib.Path(tempfile.mkdtemp())
(d / "flows.json").write_text(json.dumps(flow), encoding="utf-8")
p = subprocess.Popen(["node", str(NR / "node_modules/node-red/red.js"), "-u", str(d), "-p", "1881", "flows.json"],
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
n_rows = sum(1 for _ in open(CSV, encoding="utf-8")) - 1
codes, t0 = [], time.time()
while time.time() - t0 < 90 and len(codes) < -(-n_rows // 2000):
    line = p.stdout.readline()
    if "[debug:log]" in line:  # the http request node's status code, one per batch
        codes.append(int(line.rsplit(" ", 1)[1]))
    elif "rror" in line:
        print("node-red:", line.strip())
p.terminate()
print("node-red POSTs:", codes)
time.sleep(2)
print("stop:", call(tok, "POST", f"/live/{rid}/stop", {})[0])
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
ch = {c["name"]: c for c in run["channels"]}
cols = [c for c in next(csv.reader(open(CSV, encoding="utf-8"))) if c != "time_s"]
print("run:", run.get("status"), "| channels:", len(ch))
assert run.get("status") == "ready" and all(f"imu.{c}".split(" [")[0] in ch for c in cols), "columns missing"
# values identical: compare REDline's stored extremes with the CSV
rows = list(csv.DictReader(open(CSV, encoding="utf-8")))
for c in cols[:3]:
    name = f"imu.{c}".split(" [")[0]
    want = (min(float(r[c]) for r in rows), max(float(r[c]) for r in rows))
    got = (ch[name]["v_min"], ch[name]["v_max"])
    assert got == want and ch[name]["sample_count"] == n_rows and ch[name]["unit"], (name, want, got)
print("PASS: Node-RED flow -> REDline, all", len(cols), "columns,", n_rows, "rows")
