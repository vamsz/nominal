"""Real AIS receiver software -> REDline. AIS-catcher (jvde-github) demodulates a real 162 MHz AIS radio recording
(sigidwiki "AIS IQ.zip", 48 kHz complex WAV, one channel) and sends NMEA !AIVDM over UDP to a REDline nmea_udp feed,
as it would from an RTL-SDR at the quay. AIS-catcher needs >= 96 kHz with the channel at -/+25 kHz, so the recording
is upsampled x2 by spectral zero-padding and shifted to channel A: the radio signal itself is untouched.
Usage: python deploy/integrations/aiscatcher_feed.py <AIS-catcher.exe> <work-dir>"""
import io, pathlib, subprocess, sys, time, urllib.request, wave, zipfile

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

EXE, WORK, PORT = sys.argv[1], pathlib.Path(sys.argv[2]), 10113
ZIP = "https://www.sigidwiki.com/images/d/d3/AIS_IQ.zip"
iq = WORK / "ais96k_a.cs16"
if not iq.exists():
    req = urllib.request.Request(ZIP, headers={"User-Agent": "Mozilla/5.0 (REDline-testdata)"})
    with urllib.request.urlopen(req, timeout=300) as r, zipfile.ZipFile(io.BytesIO(r.read())) as z:
        w = wave.open(io.BytesIO(z.read("AIS IQ.wav")))
    x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2).astype(np.float32)
    spec = np.fft.fft(x[:, 0] + 1j * x[:, 1])
    h = len(spec) // 2
    u = np.fft.ifft(np.concatenate([spec[:h], np.zeros(len(spec), complex), spec[h:]]) * 2)  # 48k -> 96k
    u *= np.exp(-2j * np.pi * 25000 * np.arange(len(u)) / 96000)  # to AIS channel A (161.975 = 162.000 - 25 kHz)
    out = np.empty(2 * len(u), "<i2")
    out[0::2], out[1::2] = np.clip(u.real, -32767, 32767), np.clip(u.imag, -32767, 32767)
    WORK.mkdir(parents=True, exist_ok=True)
    out.tofile(iq)

tok = login("lead", "demo-lead")
for f in call(tok, "GET", "/connect/discovered")[1]["feeds"]:
    if f["port"] == PORT:
        call(tok, "POST", f"/live/{f['run_id']}/stop", {})
pid = call(tok, "POST", "/programs", {"name": f"INT-aiscatcher-{int(time.time())}"})[1]["id"]
s, feed = call(tok, "POST", f"/programs/{pid}/live", {"kind": "nmea_udp", "port": PORT, "app": "ais-catcher"})
assert s == 201, feed
rid = feed["id"]
time.sleep(3)  # the live agent opens the port
res = subprocess.run([EXE, "-r", "CS16", str(iq), "-s", "96000", "-o", "1", "-u", "127.0.0.1", str(PORT)],
                     capture_output=True, text=True, timeout=120)
sent = [ln for ln in res.stdout.splitlines() if ln.startswith("!AIVDM")]
print("AIS-catcher decoded and sent", len(sent), "sentences")
time.sleep(3)
call(tok, "POST", f"/live/{rid}/stop", {})
for _ in range(30):
    run = call(tok, "GET", f"/runs/{rid}")[1]
    if run.get("status") in ("ready", "failed"):
        break
    time.sleep(2)
names = [c["name"] for c in run.get("channels", [])]
tracks = call(tok, "GET", f"/runs/{rid}/tracks")[1]["tracks"]
print("run:", run["status"], "| channels:", len(names), "| vessels on map:",
      [(t["name"], t["lat"][0], t["lon"][0]) for t in tracks if t["kind"] == "vessel"])
assert sent and run["status"] == "ready" and any(t["kind"] == "vessel" for t in tracks), "AIS-catcher -> REDline failed"
