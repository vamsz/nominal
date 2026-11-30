"""1 GB real-ULog ingest benchmark (CLAUDE.md budget: 1 GB ULog ingested < 2 min on 8 cores) against the running stack.

Public PX4 logs top out near 300 MB (PX4 Flight Review's upload cap), so "1 GB" is four genuine ~310 MB flight logs
from four different aircraft, uploaded together the way a range day lands. Nothing is synthetic or concatenated.

    python deploy/bench_ulog.py [--cpus 8] [--out docs/bench-ulog-1gb.json]

Fetches the logs into testdata/bench/ (SHA-256 pinned, gitignored), limits the worker container to --cpus, logs in as
the demo program lead, then measures (1) one log alone and (2) all four at once: upload time and ingest time
(upload accepted -> run "ready" with every sample in ClickHouse)."""

import argparse
import hashlib
import json
import pathlib
import platform
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from kc import call, login
from loadtest import upload

ROOT = pathlib.Path(__file__).resolve().parents[1]
BENCH = ROOT / "testdata" / "bench"
# genuine public flights on PX4 Flight Review (https://review.px4.io/plot_app?log=<id>)
LOGS = [
    "cda63f05-d835-4f31-b9f1-aa61fc032dc3",  # VTOL, PX4FMU-v2, PX4 v1.8.2, 2 h 9 min
    "81e8a427-3409-4035-9223-32972b79c951",  # VTOL, CUAV X7 Pro, 2 h
    "f67cc7c0-3e98-4fab-86e6-8da91ba8b02f",  # VTOL, Pixhawk 5X, PX4 v1.13.0, 1 h 53 min
    "52011bbb-0bd3-40f7-93b5-95971760fd72",  # quadrotor, AMOVLAB ICF6, PX4 v1.15.4, 2 h 7 min
]
PINS = BENCH / "SHA256SUMS"


def sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def fetch() -> list[pathlib.Path]:
    BENCH.mkdir(parents=True, exist_ok=True)
    pins = dict(ln.split()[::-1] for ln in PINS.read_text().splitlines() if ln.strip()) if PINS.exists() else {}
    out = []
    for lid in LOGS:
        p = BENCH / f"{lid}.ulg"
        if not p.exists():
            urllib.request.urlretrieve(f"https://cdn.logs.px4.io/{lid}.ulg", p)
        assert p.read_bytes()[:4] == b"ULog", p
        h = sha(p)
        assert pins.get(p.name, h) == h, f"{p.name}: SHA-256 changed"
        pins[p.name] = h
        out.append(p)
    PINS.write_text("".join(f"{h}  {n}\n" for n, h in sorted(pins.items())))
    return out


def ingest(tok: str, pid: str, path: pathlib.Path) -> dict:
    t0 = time.perf_counter()
    run = upload(tok, pid, path)
    t_up = time.perf_counter()
    while (st := call(tok, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
        time.sleep(0.5)
    t1 = time.perf_counter()
    assert st["status"] == "ready", st.get("error")
    return {"file": path.name, "mb": round(path.stat().st_size / 1e6, 1), "channels": len(st["channels"]),
            "samples": st["sample_count"], "upload_s": round(t_up - t0, 1), "ingest_s": round(t1 - t_up, 1),
            "total_s": round(t1 - t0, 1), "run_id": run["id"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cpus", type=float, default=8)
    ap.add_argument("--out", default=str(ROOT / "docs" / "bench-ulog-1gb.json"))
    a = ap.parse_args()
    files = fetch()
    subprocess.run(["docker", "update", "--cpus", str(a.cpus), "redline-worker-1"], check=True, capture_output=True)
    tok = login("lead", "demo-lead")
    code, prog = call(tok, "POST", "/programs", {"name": f"Ingest benchmark {time.strftime('%Y-%m-%d %H:%M:%S')}"})
    assert code == 201, prog

    single = ingest(tok, prog["id"], files[0])
    print(f"single  {single['mb']} MB, {single['samples']:,} samples, {single['channels']} channels: "
          f"upload {single['upload_s']} s + ingest {single['ingest_s']} s = {single['total_s']} s")

    # a fresh program: ingest is idempotent per program, so the single-run log would otherwise be skipped
    code, prog = call(tok, "POST", "/programs", {"name": f"Ingest benchmark batch {time.strftime('%H:%M:%S')}"})
    assert code == 201, prog
    t0 = time.perf_counter()
    with ThreadPoolExecutor(len(files)) as ex:
        runs = list(ex.map(lambda p: ingest(tok, prog["id"], p), files))
    wall = time.perf_counter() - t0
    mb, samples = sum(r["mb"] for r in runs), sum(r["samples"] for r in runs)
    print(f"batch   {len(runs)} logs, {mb:.0f} MB, {samples:,} samples: {wall:.1f} s wall "
          f"({mb / wall:.1f} MB/s, {samples / wall / 1e6:.2f} M samples/s) -> budget 120 s: "
          f"{'PASS' if wall < 120 else 'FAIL'}")
    for r in runs:
        print(f"        {r['file'][:8]}  {r['mb']} MB  upload {r['upload_s']} s  ingest {r['ingest_s']} s")
    json.dump({"date": time.strftime("%Y-%m-%d %H:%M:%S"), "worker_cpus": a.cpus, "host": platform.platform(),
               "single": single, "batch": {"wall_s": round(wall, 1), "mb": mb, "samples": samples, "runs": runs},
               "budget_s": 120, "pass": wall < 120}, open(a.out, "w"), indent=2)


if __name__ == "__main__":
    main()
