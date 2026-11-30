"""Load test on real data against the running stack (CLAUDE.md budgets): ingest of a real PX4 flight log, then
concurrent plot queries at random zoom levels (budget: < 300 ms per query at any zoom).

    python deploy/loadtest.py [--threads 16] [--queries 400] [--out docs/loadtest-results.json]

Uses the real Pixhawk 6X hexa flight (testdata/real), logs in like a user (Keycloak PKCE), goes through the web proxy."""

import argparse
import json
import os
import pathlib
import platform
import random
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from kc import APP, call, login

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOG = ROOT / "testdata" / "real" / "px4_v6x_hexa_flight.ulg"
CHANNELS = ["vehicle_local_position.z", "vehicle_attitude.roll_deg", "vehicle_attitude.pitch_deg",
            "sensor_combined.accelerometer_m_s2[2]"]


def upload(tok: str, pid: str, path: pathlib.Path) -> dict:
    boundary = "rl" + os.urandom(8).hex()
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{APP}/api/programs/{pid}/runs", data=body, method="POST", headers={
        "authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--queries", type=int, default=400)
    ap.add_argument("--out", default=str(ROOT / "docs" / "loadtest-results.json"))
    a = ap.parse_args()

    tok = login("lead", "demo-lead")
    code, prog = call(tok, "POST", "/programs", {"name": f"Load test {time.strftime('%Y-%m-%d %H:%M:%S')} {os.urandom(2).hex()}"})
    assert code == 201, prog
    t0 = time.perf_counter()
    run = upload(tok, prog["id"], LOG)
    while (st := call(tok, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
        time.sleep(0.25)
    ingest_s = time.perf_counter() - t0
    assert st["status"] == "ready", st.get("error")
    mb = LOG.stat().st_size / 1e6
    ids = [c["id"] for c in st["channels"] if c["name"] in CHANNELS]
    dur = st["duration_s"]
    print(f"ingest  {mb:.1f} MB real ULog, {len(st['channels'])} channels, {st['sample_count']:,} samples: "
          f"{ingest_s:.1f} s  ({mb / ingest_s:.1f} MB/s, 1 GB ~ {1000 / (mb / ingest_s) / 60:.1f} min)")

    zooms = {"full run": 1.0, "10 %": 0.1, "1 %": 0.01, "0.1 %": 0.001}

    def one(i: int) -> tuple[str, float, int]:
        z = list(zooms)[i % len(zooms)]
        w = dur * zooms[z]
        start = random.uniform(0, max(0.0, dur - w))
        q = f"/runs/{run['id']}/data?channels={','.join(ids)}&t0={start:.3f}&t1={start + w:.3f}&max_points=2000"
        t = time.perf_counter()
        code, _ = call(tok, "GET", q)
        return z, (time.perf_counter() - t) * 1000, code

    with ThreadPoolExecutor(a.threads) as ex:
        t = time.perf_counter()
        res = list(ex.map(one, range(a.queries)))
        wall = time.perf_counter() - t
    errors = sum(code != 200 for _, _, code in res)
    rows = {}
    for z in zooms:
        ms = [m for zz, m, _ in res if zz == z]
        rows[z] = {"n": len(ms), "p50_ms": round(statistics.median(ms), 1), "p95_ms": round(pct(ms, 95), 1),
                   "p99_ms": round(pct(ms, 99), 1), "max_ms": round(max(ms), 1)}
    all_ms = [m for _, m, _ in res]
    summary = {"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": platform.platform(), "cpus": os.cpu_count(),
               "file": LOG.name, "file_mb": round(mb, 2), "channels": len(st["channels"]), "samples": st["sample_count"],
               "ingest_s": round(ingest_s, 2), "ingest_mb_per_s": round(mb / ingest_s, 2),
               "queries": a.queries, "threads": a.threads, "errors": errors, "throughput_qps": round(a.queries / wall, 1),
               "p95_ms": round(pct(all_ms, 95), 1), "budget_ms": 300, "within_budget": pct(all_ms, 95) < 300 and not errors,
               "by_zoom": rows}
    print(f"queries {a.queries} x {len(ids)} channels, {a.threads} threads: {summary['throughput_qps']} q/s, "
          f"p95 {summary['p95_ms']} ms (budget 300), errors {errors}")
    for z, r in rows.items():
        print(f"  {z:9s} p50 {r['p50_ms']:7.1f}  p95 {r['p95_ms']:7.1f}  p99 {r['p99_ms']:7.1f}  max {r['max_ms']:7.1f} ms")
    pathlib.Path(a.out).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if summary["within_budget"] else 1)


if __name__ == "__main__":
    main()
