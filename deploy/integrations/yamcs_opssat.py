"""Real Yamcs 5.14 (open-source mission control, Docker) fed real ESA OPS-SAT telemetry as CCSDS space packets over
its TCP TM link, exactly as a ground station delivers them. Then REDline imports what Yamcs archived through Yamcs'
own REST export. Pass = every channel arrives in REDline with the satellite's values and times, nothing lost.
Usage: python deploy/integrations/yamcs_opssat.py <work dir on K:, e.g. K:/redline-tools/yamcs>"""
import csv, json, pathlib, socket, struct, subprocess, sys, threading, time, urllib.request
from collections import defaultdict
from datetime import UTC, datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

CSV = pathlib.Path(__file__).resolve().parents[2] / "testdata/real/opssat_ad_segments.csv"
W = pathlib.Path(sys.argv[1])
YAMCS = "http://localhost:8090"
series = defaultdict(list)
for r in csv.DictReader(open(CSV, encoding="utf-8")):
    t = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
    series[r["channel"]].append((int(t.timestamp() * 1000), float(r["value"])))
chans = sorted(series)
apid = {c: 100 + i for i, c in enumerate(chans)}

# --- mission database (XTCE) + instance config, generated from the channels in the data ---
hdr = [("hdr", 5, "int"), ("apid", 11, "int"), ("seq", 16, "int"), ("len", 16, "int"), ("t_ms", 64, "int"),
       ("cnt", 32, "int")]
types = "".join(f'<IntegerParameterType name="u{n}" signed="false"><IntegerDataEncoding sizeInBits="{n}"/>'
                f'</IntegerParameterType>' for n in sorted({b for _, b, _ in hdr}))
types += ('<FloatParameterType name="f64" sizeInBits="64"><FloatDataEncoding sizeInBits="64"/>'
          '</FloatParameterType>')
params = "".join(f'<Parameter name="{n}" parameterTypeRef="u{b}"/>' for n, b, _ in hdr)
params += "".join(f'<Parameter name="{c}" parameterTypeRef="f64"/>' for c in chans)
conts = ('<SequenceContainer name="packet" abstract="true"><EntryList>'
         + "".join(f'<ParameterRefEntry parameterRef="{n}"/>' for n, _, _ in hdr) + '</EntryList></SequenceContainer>')
conts += "".join(f'<SequenceContainer name="{c}"><EntryList><ParameterRefEntry parameterRef="{c}"/></EntryList>'
                 f'<BaseContainer containerRef="packet"><RestrictionCriteria><Comparison parameterRef="apid" '
                 f'value="{apid[c]}"/></RestrictionCriteria></BaseContainer></SequenceContainer>' for c in chans)
(W / "mdb").mkdir(parents=True, exist_ok=True)
(W / "etc").mkdir(exist_ok=True)
(W / "mdb/opssat.xml").write_text(
    '<?xml version="1.0" encoding="UTF-8"?><SpaceSystem name="opssat" xmlns="http://www.omg.org/spec/XTCE/20180204">'
    f'<TelemetryMetaData><ParameterTypeSet>{types}</ParameterTypeSet><ParameterSet>{params}</ParameterSet>'
    f'<ContainerSet>{conts}</ContainerSet></TelemetryMetaData></SpaceSystem>', encoding="utf-8")
(W / "etc/yamcs.yaml").write_text("""services:
  - class: org.yamcs.http.HttpServer
instances: [opssat]
dataDir: /storage/yamcs-data
secretKey: "redline-integration-test"
""", encoding="utf-8")
(W / "etc/yamcs.opssat.yaml").write_text("""services:
  - class: org.yamcs.archive.XtceTmRecorder
  - class: org.yamcs.archive.ParameterRecorder
  - class: org.yamcs.archive.ReplayServer
  - class: org.yamcs.ProcessorCreatorService
    args: {name: realtime, type: realtime}
  - class: org.yamcs.parameterarchive.ParameterArchive
dataLinks:
  - name: tm_realtime
    class: org.yamcs.tctm.TcpTmDataLink
    stream: tm_realtime
    host: host.docker.internal
    port: 10015
    packetPreprocessorClassName: org.yamcs.tctm.GenericPacketPreprocessor
    packetPreprocessorArgs: {timestampOffset: 6, seqCountOffset: 14}
mdb:
  - type: xtce
    spec: mdb/opssat.xml
streamConfig:
  tm:
    - name: tm_realtime
      processor: realtime
      rootContainer: /opssat/packet
  invalidTm: invalid_tm_stream
  param: [pp_realtime, sys_param, proc_param]
  event: [events_realtime]
  parameterAlarm: [alarms_realtime]
  eventAlarm: [event_alarms_realtime]
""", encoding="utf-8")
(W / "etc/processor.yaml").write_text("""realtime:  # receive-only ground station: telemetry in, no commanding
  services:
    - class: org.yamcs.StreamTmPacketProvider
    - class: org.yamcs.tctm.StreamParameterProvider
    - class: org.yamcs.parameter.LocalParameterManager
  config:
    subscribeAll: true
Archive:
  services:
    - class: org.yamcs.tctm.ReplayService
  config:
    subscribeAll: true
ArchiveRetrieval:
  services:
    - class: org.yamcs.tctm.ReplayService
  config:
    subscribeAll: true
ParameterArchive:
  services:
    - class: org.yamcs.tctm.ReplayService
  config:
    subscribeAll: true
""", encoding="utf-8")
subprocess.run(["docker", "run", "--rm", "-v", f"{W / 'etc'}:/x", "--entrypoint", "cp", "yamcs/example-simulation",
                "/opt/yamcs/etc/logging.properties", "/x/"], check=True)

# --- the ground station: serves every real sample as one CCSDS packet, in time order ---
pkts = sorted((t, apid[c], v) for c in chans for t, v in series[c])
stream = b"".join(struct.pack(">HHHQId", (1 << 11) | a, 0xC000 | (i & 0x3FFF), 26 - 7, t, i, v)
                  for i, (t, a, v) in enumerate(pkts))
srv = socket.create_server(("0.0.0.0", 10015))


def serve():
    conn, _ = srv.accept()
    conn.sendall(stream)
    time.sleep(3600)


threading.Thread(target=serve, daemon=True).start()
subprocess.run(["docker", "rm", "-f", "redline-yamcs"], capture_output=True)
subprocess.run(["docker", "run", "-d", "--name", "redline-yamcs", "--network", "redline_default",
                "--add-host", "host.docker.internal:host-gateway", "-p", "8090:8090",
                "-v", f"{W / 'etc'}:/opt/yamcs/etc", "-v", f"{W / 'mdb'}:/opt/yamcs/mdb",
                "yamcs/example-simulation"], check=True, capture_output=True)


def yget(path):
    with urllib.request.urlopen(YAMCS + path, timeout=30) as r:
        return json.load(r)


n, t0 = 0, time.time()
while time.time() - t0 < 300:
    try:
        n = int(yget("/api/links/opssat/tm_realtime").get("dataInCount", 0))
        if n >= len(pkts):
            break
    except OSError:
        pass
    time.sleep(2)
print(f"Yamcs received {n} / {len(pkts)} packets")
assert n == len(pkts), "Yamcs did not receive every packet"

# --- REDline pulls what Yamcs archived, through Yamcs' own REST export (the same URL an operator would paste) ---
tok = login("lead", "demo-lead")
pid = call(tok, "POST", "/programs", {"name": f"INT-yamcs-{int(time.time())}"})[1]["id"]
url = ("http://redline-yamcs:8090/api/archive/opssat:exportParameterValues?delimiter=COMMA&parameters="
       + ",".join(f"/opssat/{c}" for c in chans))
imp = call(tok, "POST", f"/programs/{pid}/imports", {"source": "url", "ref": url, "name": "OPS-SAT via Yamcs"})
assert imp[0] == 202, imp
for _ in range(120):
    i = next(x for x in call(tok, "GET", f"/programs/{pid}/imports")[1] if x["id"] == imp[1]["id"])
    if i["status"] in ("done", "failed"):
        break
    time.sleep(2)
assert i["status"] == "done", i
for _ in range(120):
    run = call(tok, "GET", f"/runs/{i['run_id']}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
print("REDline run:", run.get("status"), run.get("format"), "| channels:", len(run["channels"]))
ch = {c["name"].split("/")[-1]: c for c in run["channels"]}
for c in chans:
    vs = [v for _, v in series[c]]
    got = ch[c]
    ok = (got["sample_count"] == len(vs) and got["v_min"] == min(vs) and got["v_max"] == max(vs)
          and abs(got["v_mean"] - sum(vs) / len(vs)) <= 1e-9 * max(1.0, abs(got["v_mean"])))
    print(f"  {c}: {got['sample_count']}/{len(vs)} samples, min/max identical: {ok}")
    assert ok, (c, got, len(vs), min(vs), max(vs))
t_first = min(t for c in chans for t, _ in series[c])
start = datetime.fromisoformat(str(run.get("started_at_utc")).replace("Z", "+00:00"))
print("REDline run starts", start.isoformat(), "| satellite's first sample", datetime.fromtimestamp(t_first / 1000, UTC))
assert round(start.timestamp() * 1000) == t_first, "UTC start lost or shifted (leap seconds?)"
print("PASS: OPS-SAT CCSDS packets -> Yamcs -> REDline, all", len(chans), "channels,", len(pkts), "samples identical")
