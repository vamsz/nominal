"""Real Telegraf (InfluxData, winget) -> REDline HTTP push. Telegraf reads the real IMU CSV (PX4 flight, pyulog sample) and
posts InfluxDB line protocol with a program API key, exactly as a lab rig would. Pass = every column arrives as a channel
and the run saves.
Usage: python deploy/integrations/telegraf_push.py <path to telegraf.exe>"""
import pathlib, subprocess, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import APP, call, login  # noqa: E402

CSV = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/sample_imu.csv"
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-telegraf-{int(time.time())}"})[1]["id"]
key = call(tok, "POST", f"/programs/{pid}/api-keys", {"name": "telegraf"})[1]["token"]
rid = call(tok, "POST", f"/programs/{pid}/live", {"kind": "push", "name": "Telegraf IMU", "app": "telegraf"})[1]["id"]
cols = CSV.read_text(encoding="utf-8").splitlines()[0].split(",")
conf = pathlib.Path(tempfile.mkdtemp()) / "telegraf.conf"
conf.write_text(f"""[agent]
  omit_hostname = true
  flush_interval = "1s"
  metric_batch_size = 5000
  metric_buffer_limit = 200000
[[inputs.file]]
  files = ['{CSV}']
  data_format = "csv"
  csv_header_row_count = 1
  csv_timestamp_column = "time_s"
  csv_timestamp_format = "unix"
  name_override = "imu"
[[outputs.http]]
  url = "{APP}/api/live/{rid}/write"
  method = "POST"
  data_format = "influx"
  [outputs.http.headers]
    Authorization = "Bearer {key}"
    Content-Type = "text/plain"
""", encoding="utf-8")
r = subprocess.run([sys.argv[1], "--config", str(conf), "--once"], capture_output=True, text=True, timeout=120)
print("telegraf exit:", r.returncode, (r.stdout + r.stderr).strip().splitlines()[-4:])
time.sleep(3)
print("stop:", call(tok, "POST", f"/live/{rid}/stop", {})[0])
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
ch = run["channels"]
names = [c["name"] for c in ch]
print("run:", run.get("status"), "| channels:", len(names), names[:8], "| sample channel:", ch[0])
assert run.get("status") == "ready" and len(names) >= len(cols) - 1, "Telegraf push did not land all IMU columns"
units = {c["name"]: c["unit"] for c in ch}
assert units["imu.accel_x"] == "m/s²" and units["imu.gyro_z"] == "rad/s", units  # units survive the push path
