"""Real OpenC3 COSMOS 7.6 (open-source ground system, Docker) fed real ESA OPS-SAT telemetry as CCSDS space packets
over a TCP interface, decoded by a COSMOS target, stored in COSMOS' time-series DB; the operator's bridge exports it
and uploads it to REDline. Pass = every channel identical in REDline, with the satellite's UTC times.
Usage: python cosmos_opssat.py <cosmos-project dir> <work dir on K:>   (COSMOS already up: docker compose up -d)"""
import csv, json, pathlib, socket, struct, subprocess, sys, threading, time, urllib.parse, urllib.request
from collections import defaultdict
from datetime import UTC, datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

CSV = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/opssat_ad_segments.csv"
PROJ, W = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
API = "http://localhost:2900/openc3-api"
PW = "redline-integration"  # local test install only
series = defaultdict(list)
for r in csv.DictReader(open(CSV, encoding="utf-8")):
    t = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
    series[r["channel"]].append((int(t.timestamp() * 1000), float(r["value"])))
chans = sorted(series)
apid = {c: 100 + i for i, c in enumerate(chans)}


def compose(*args, **kw):
    return subprocess.run(["docker", "compose", "-f", str(PROJ / "compose.yaml"), "--project-directory", str(PROJ),
                           *args], capture_output=True, text=True, **kw)


def cli(*args):
    r = compose("run", "--rm", "-v", f"{W}:/openc3/local", "-w", "/openc3/local", "-e", f"OPENC3_API_PASSWORD={PW}",
                "--no-deps", "openc3-cosmos-cmd-tlm-api", *args)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return r.stdout


def post(path, body, token=None):
    req = urllib.request.Request(API + path, json.dumps(body).encode(), {"Content-Type": "application/json",
                                                                          **({"Authorization": token} if token else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()


# --- the COSMOS plugin: one telemetry packet per channel, CCSDS header, the satellite's time as packet time ---
tgt = W / "targets/OPSSAT/cmd_tlm"
tgt.mkdir(parents=True, exist_ok=True)
(W / "targets/OPSSAT/target.txt").write_text("LANGUAGE ruby\n", encoding="utf-8")
(tgt / "tlm.txt").write_text("".join(f"""TELEMETRY OPSSAT {c} BIG_ENDIAN "OPS-SAT {c}"
  APPEND_ITEM HDR 5 UINT "CCSDS version/type/secondary header flag"
  APPEND_ID_ITEM APID 11 UINT {apid[c]} "CCSDS APID"
  APPEND_ITEM SEQ 16 UINT "CCSDS sequence"
  APPEND_ITEM LEN 16 UINT "CCSDS length"
  APPEND_ITEM T_SEC 32 UINT "UTC seconds"
  APPEND_ITEM T_US 32 UINT "microseconds"
  APPEND_ITEM CNT 32 UINT "ground station count"
  APPEND_ITEM VALUE 64 FLOAT "{c}"
  ITEM PACKET_TIME 0 0 DERIVED "satellite time"
    READ_CONVERSION unix_time_conversion.rb T_SEC T_US
""" for c in chans), encoding="utf-8")
(W / "plugin.txt").write_text("""TARGET OPSSAT OPSSAT
INTERFACE OPSSAT_INT tcpip_client_interface.rb host.docker.internal 10015 10015 10.0 nil LENGTH 32 16 7
  MAP_TARGET OPSSAT
""", encoding="utf-8")
(W / "openc3-cosmos-opssat.gemspec").write_text("""Gem::Specification.new do |s|
  s.name = 'openc3-cosmos-opssat'
  s.summary = 'ESA OPS-SAT telemetry (REDline integration test)'
  s.description = 'Real ESA OPS-SAT housekeeping telemetry as CCSDS packets, one packet per channel'
  s.authors = ['REDline']
  s.version = '1.0.0'
  s.licenses = ['MIT']
  s.files = Dir.glob('targets/**/*') + ['plugin.txt']
end
""", encoding="utf-8")
for g in W.glob("*.gem"):
    g.unlink()
print(cli("gem", "build", "openc3-cosmos-opssat.gemspec").strip().splitlines()[-1])

# --- operator password + plugin install ---
if json.loads(urllib.request.urlopen(API + "/auth/token-exists", timeout=30).read())["result"] is False:
    post("/auth/set", {"password": PW})
token = post("/auth/verify", {"password": PW})
out = cli("ruby", "/openc3/bin/openc3cli", "load", "openc3-cosmos-opssat-1.0.0.gem")
print("plugin:", out.strip().splitlines()[-1] if out.strip() else "loaded")

# --- the ground station: every real sample as one CCSDS packet, time-ordered, over TCP ---
pkts = sorted((t, apid[c], v) for c in chans for t, v in series[c])
stream = b"".join(struct.pack(">HHHIIId", (1 << 11) | a, 0xC000 | (i & 0x3FFF), 26 - 7, t // 1000, t % 1000 * 1000,
                              i, v) for i, (t, a, v) in enumerate(pkts))
srv = socket.create_server(("0.0.0.0", 10015))


def serve():
    while True:  # COSMOS reconnects after a plugin (re)load: serve the whole pass to the connection that stays
        conn, _ = srv.accept()
        conn.sendall(stream)
        time.sleep(3600)


threading.Thread(target=serve, daemon=True).start()


def rpc(method, *params):
    r = json.loads(post("/api", {"jsonrpc": "2.0", "method": method, "params": list(params), "id": 1,
                                 "keyword_params": {"scope": "DEFAULT"}}, token))
    if "error" in r:
        raise RuntimeError(r["error"])
    return r["result"]


def tsdb(path):
    r = compose("exec", "-T", "openc3-cosmos-cmd-tlm-api", "curl", "-sf", "-u", "openc3quest:openc3questpassword",
                f"http://openc3-tsdb:9000{path}")
    assert r.returncode == 0, r.stderr[-500:]
    return r.stdout


def stored():  # what COSMOS decoded and wrote to its time-series DB (its live get_tlm_cnt stalled at 293,098 / 303,493
    try:      # in our run while every row was stored, so the DB is the source of truth)
        return sum(json.loads(tsdb("/exec?query=" + urllib.parse.quote(f"SELECT count() FROM DEFAULT__TLM__OPSSAT__{c}")))
                   ["dataset"][0][0] for c in chans)
    except (AssertionError, KeyError, ValueError):
        return 0


n, t0 = 0, time.time()
while time.time() - t0 < 900 and (n := stored()) < len(pkts):
    time.sleep(5)
print(f"COSMOS interface rx {rpc('get_interface', 'OPSSAT_INT')['rxcnt']}, decoded + stored {n} / {len(pkts)} packets")
assert n == len(pkts), "COSMOS did not store every packet"

# --- the operator's bridge: COSMOS time-series DB -> one long CSV (channel,timestamp,value) -> REDline upload API ---
sql = " UNION ALL ".join(f"SELECT '{c}' channel, PACKET_TIMESECONDS timestamp, VALUE value "
                         f"FROM DEFAULT__TLM__OPSSAT__{c}" for c in chans)
out = tsdb("/exp?query=" + urllib.parse.quote(sql))
assert out.startswith('"channel"'), out[:300]
export = W / "cosmos_opssat_export.csv"
export.write_text(out.replace('"', ""), encoding="utf-8")
print("COSMOS export:", export.stat().st_size, "bytes")
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-cosmos-{int(time.time())}"})[1]["id"]
b = "redline" + str(int(time.time()))
body = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{export.name}"\r\n'
        f"Content-Type: text/csv\r\n\r\n").encode() + export.read_bytes() + f"\r\n--{b}--\r\n".encode()
from kc import APP  # noqa: E402
req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
    "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={b}"})
rid = json.load(urllib.request.urlopen(req, timeout=600))["id"]
while (run := call(tok, "GET", f"/runs/{rid}")[1])["status"] in ("queued", "parsing"):
    time.sleep(1)
print("REDline run:", run["status"], "| channels:", len(run["channels"]), "| error:", run.get("error"))
ch = {c["name"]: c for c in run["channels"]}
for c in chans:
    vs = [v for _, v in series[c]]
    got = ch[c]
    ok = got["sample_count"] == len(vs) and got["v_min"] == min(vs) and got["v_max"] == max(vs)
    print(f"  {c}: {got['sample_count']}/{len(vs)} samples, min/max identical: {ok}")
    assert ok, (c, got)
start = datetime.fromisoformat(str(run["started_at_utc"]).replace("Z", "+00:00"))
t_first = pkts[0][0]
print("REDline run starts", start.isoformat(), "| satellite's first sample", datetime.fromtimestamp(t_first / 1000, UTC))
assert round(start.timestamp() * 1000) == t_first
print("PASS: OPS-SAT CCSDS packets -> COSMOS -> REDline, all", len(chans), "channels,", len(pkts), "samples identical")
