"""OPC UA test stand -> real Telegraf (inputs.opcua) -> REDline HTTP push. An open-source OPC UA server (asyncua)
plays the real PX4 IMU CSV into one variable per column; Telegraf polls them over OPC UA every 100 ms, as it would a
PLC, and posts line protocol with a program API key. Pass = every column arrives and every stored sample is a value
the server actually served (nothing invented, nothing rounded).
Usage: python opcua_telegraf.py <telegraf.exe> <python of the asyncua venv>"""
import csv, pathlib, subprocess, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import APP, call, login  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
CSV = HERE.parents[1] / "testdata/real/sample_imu.csv"
rows = list(csv.reader(open(CSV, encoding="utf-8")))
cols = {h.split(" [")[0]: i for i, h in enumerate(rows[0]) if h != "time_s"}
served = {c: {float(r[i]) for r in rows[1:]} for c, i in cols.items()}

tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-opcua-{int(time.time())}"})[1]["id"]
key = call(tok, "POST", f"/programs/{pid}/api-keys", {"name": "telegraf-opcua"})[1]["token"]
rid = call(tok, "POST", f"/programs/{pid}/live", {"kind": "push", "name": "OPC UA stand", "app": "telegraf"})[1]["id"]

srv = subprocess.Popen([sys.argv[2], str(HERE / "opcua_server.py"), str(CSV), "20"], stdout=subprocess.PIPE, text=True)
ns = srv.stdout.readline().split()[1]  # "ns 2": server is up
nodes = ",\n    ".join(f'{{name="{c}", namespace="{ns}", identifier_type="s", identifier="{c}"}}' for c in cols)
conf = pathlib.Path(tempfile.mkdtemp()) / "telegraf.conf"
conf.write_text(f"""[agent]
  interval = "100ms"
  flush_interval = "1s"
  omit_hostname = true
[[inputs.opcua]]
  name = "stand"
  endpoint = "opc.tcp://127.0.0.1:4840/redline/"
  security_policy = "None"
  security_mode = "None"
  auth_method = "Anonymous"
  nodes = [
    {nodes}
  ]
[[outputs.http]]
  url = "{APP}/api/live/{rid}/write"
  method = "POST"
  data_format = "influx"
  [outputs.http.headers]
    Authorization = "Bearer {key}"
    Content-Type = "text/plain"
""", encoding="utf-8")
tg = subprocess.Popen([sys.argv[1], "--config", str(conf)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(15)
tg.terminate()
srv.terminate()
log = tg.communicate(timeout=30)[0]
print("telegraf errors:", [ln for ln in log.splitlines() if " E! " in ln][:3])
print("stop:", call(tok, "POST", f"/live/{rid}/stop", {})[0])
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
ch = {c["name"]: c for c in run["channels"]}
print("run:", run.get("status"), "| channels:", sorted(ch))
assert run.get("status") == "ready" and all(f"stand.{c}" in ch for c in cols), "OPC UA columns missing"
ids = ",".join(ch[f"stand.{c}"]["id"] for c in cols)
data = call(tok, "GET", f"/runs/{rid}/data?channels={ids}&max_points=20000")[1]["channels"]
for c in cols:
    s = data[ch[f"stand.{c}"]["id"]]
    vals = set(s["min"]) | set(s["max"])
    bad = [v for v in vals if v not in served[c]]
    print(f"stand.{c}: {ch[f'stand.{c}']['sample_count']} samples, not served by the stand: {len(bad)}")
    assert ch[f"stand.{c}"]["sample_count"] >= 50 and not bad, (c, bad[:3])
print("PASS: OPC UA stand -> Telegraf -> REDline, every sample is a real served value")
