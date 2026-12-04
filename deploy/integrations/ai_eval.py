"""Does the AI Analyst find what is really wrong? Real recordings with a known truth are uploaded, the analyst is
asked one open question per run ("what is wrong?"), and its answer is scored against that truth.

    python deploy/integrations/ai_eval.py            # against http://localhost:3000, lead / demo-lead
    UAVFD=K:/redline-tools/data/uavfd python ...     # + the chipped-blade case (4 healthy flights + the faulty one)

Truth (each verified in the data first, see api/tests/test_health.py):
  sample.ulg               PX4 logged "no barometer found" 4x
  px4_v6x_hexa_flight.ulg  PX4 failsafe; IMU spikes together at t~459.4 s
  nuway_shuttle_120s.mcap  GNSS position covariance frozen for 43.6 s (receiver stopped updating)
  gopro_hero6_gps.mp4      GPS lost for 12 s
  ardupilot_plane .bin     servos C2/C6 at their 2005 us travel limit, 22 episodes
  kenworth drive (+DBC)    healthy drive: nothing alarming may be claimed
  UAV-FD FAULT_M4_10       10 % chipped blade: vibration above every healthy flight of this hexarotor
"""
import json
import os
import pathlib
import re
import secrets
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import APP, call, login  # noqa: E402

REAL = pathlib.Path(__file__).resolve().parents[2] / "testdata" / "real"
Q = ("Review run {id} like a senior flight test engineer. What is wrong in this recording? "
     "List the real problems most severe first, with channel and time. If nothing is wrong, say so.")

CASES = [  # (file, dbc, must match ALL of these regexes (case-insensitive), must NOT match)
    ("sample.ulg", None, [r"baro"], None),
    ("px4_v6x_hexa_flight.ulg", None, [r"failsafe", r"459"], None),
    ("nuway_shuttle_120s.mcap", None, [r"gnss|gps|nav_sat|position", r"froze|frozen|stopped|stuck"], None),
    ("gopro_hero6_gps.mp4", None, [r"gps", r"12(\.\d+)? ?s|no samples|dropout|lost"], None),
    ("ardupilot_plane_20170710.bin", None, [r"rcou|servo", r"2005|limit|travel|saturat|pinned"], None),
    ("kenworth_t660_drive.log", "j1939_demo.dbc", [r"no (real |significant )?(problems|issues|faults)|nothing|"
                                                   r"no findings|healthy|clean"], r"fail(ed|ure)|fault detected"),
]


def upload(tok, pid, path, dbc=None):
    boundary = secrets.token_hex(12)
    parts = [("file", path)] + ([("dbc", dbc)] if dbc else [])
    body = b"".join(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{f.name}\"\r\n"
                    f"Content-Type: application/octet-stream\r\n\r\n".encode() + f.read_bytes() + b"\r\n"
                    for field, f in parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
        "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=600) as r:
        run = json.load(r)
    while (st := call(tok, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
        time.sleep(1)
    assert st["status"] == "ready", (path.name, st["error"])
    for _ in range(120):  # the scan runs right after ingest
        h = call(tok, "GET", f"/runs/{run['id']}/health")[1]
        if "channels" in h:
            return run["id"], h
        time.sleep(1)
    return run["id"], h


def ask(tok, rid):
    t = time.perf_counter()
    s, r = call(tok, "POST", "/analyst/ask", {"question": Q.format(id=rid)})
    return s, r, time.perf_counter() - t


def judge(answer, must, must_not):
    hits = [bool(re.search(p, answer, re.I)) for p in must]
    bad = bool(must_not and re.search(must_not, answer, re.I))
    return all(hits) and not bad, hits, bad


def main():
    tok = login("lead", "demo-lead")
    print("analyst:", call(tok, "GET", "/analyst/status")[1])
    _, p = call(tok, "POST", "/programs", {"name": "AI-eval-" + secrets.token_hex(3), "description": "AI eval"})
    cases = [(REAL / f, REAL / d if d else None, m, n) for f, d, m, n in CASES]
    if os.environ.get("UAVFD"):
        d = pathlib.Path(os.environ["UAVFD"])
        for h in ("NO_FAULT1", "NO_FAULT2", "NO_FAULT3", "NO_FAULT4"):  # history first: same airframe, healthy
            upload(tok, p["id"], d / f"{h}.mat")
        cases.append((d / "FAULT_M4_10.mat", None, [r"vib", r"prop|blade|rotor|motor|balanc"], None))
    score = 0
    for path, dbc, must, must_not in cases:
        rid, h = upload(tok, p["id"], path, dbc)
        status, res, secs = ask(tok, rid)
        if status != 200:
            print("   analyst error:", res)
        answer = res.get("reply", "") if isinstance(res, dict) else str(res)
        ok, hits, bad = judge(answer, must, must_not)
        score += ok
        tools = [t.get("tool") for t in res.get("trace", [])] if isinstance(res, dict) else []
        print(f"\n### {path.name}: {'PASS' if ok else 'FAIL'}  ({secs:.0f} s, http {status}, "
              f"{h.get('total', 0)} findings, baseline runs {len(h.get('baseline_runs', []))}, tools {tools})")
        print("   must:", list(zip(must, hits, strict=True)), "| forbidden hit:", bad)
        print("   " + answer.strip().replace("\n", "\n   ")[:1800])
    print(f"\nSCORE {score}/{len(cases)}")


if __name__ == "__main__":
    main()
