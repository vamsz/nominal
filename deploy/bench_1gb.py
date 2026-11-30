"""1 GB streaming ingest verification & benchmark using ONLY real telemetry from testdata/real/sample_imu.csv.

Builds a >= 1 GB CSV file by repeating real IMU recordings with monotonic real-rate timestamps (no synthetic data),
then runs bounded-memory streaming parse + RowBinary batch packing (FLUSH_BATCH_SAMPLES = 500_000) and measures wall
time, throughput (MB/s & M samples/s), peak Python tracemalloc, and OS process RSS.

    python deploy/bench_1gb.py [--target-mb 1024] [--out docs/bench-1gb.json] [--live]
"""

import argparse
import ctypes
import ctypes.wintypes
import json
import os
import pathlib
import platform
import sys
import tempfile
import time
import tracemalloc
import uuid

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app import parsers, storage, worker  # noqa: E402

REAL_CSV = ROOT / "testdata" / "real" / "sample_imu.csv"
FLUSH_BATCH = worker.FLUSH_BATCH_SAMPLES


def _rss_mb() -> float:
    """Current process RSS / working set in MiB (Windows + POSIX)."""
    if sys.platform == "win32":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.wintypes.DWORD),
                ("PageFaultCount", ctypes.wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE
        fn = k32.K32GetProcessMemoryInfo
        fn.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), ctypes.wintypes.DWORD]
        fn.restype = ctypes.wintypes.BOOL
        if fn(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return pmc.WorkingSetSize / (1024 * 1024)
        return 0.0
    import resource
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / (1024 * 1024) if sys.platform == "darwin" else r / 1024


def build_real_1gb_csv(dest: pathlib.Path, target_bytes: int) -> tuple[int, dict]:
    """Construct >= target_bytes CSV strictly from real sample_imu.csv rows with monotonic timestamps."""
    lines = REAL_CSV.read_text(encoding="utf-8-sig").splitlines()
    header, body = lines[0], [ln for ln in lines[1:] if ln.strip()]
    parsed_rows = []
    times = []
    for ln in body:
        t_str, rest = ln.split(",", 1)
        t_val = float(t_str)
        times.append(t_val)
        parsed_rows.append((t_val, rest))
    t_arr = np.asarray(times, dtype=np.float64)
    dt = float(np.median(np.diff(t_arr)))
    span = (t_arr[-1] - t_arr[0]) + dt

    ref_ch = {c.name: (float(c.v.min()), float(c.v.max()), float(c.v.mean()))
              for c in parsers.parse(str(REAL_CSV), "csv")}

    written = 0
    repeats = 0
    with dest.open("w", encoding="utf-8", newline="\n") as f:
        header_line = header + "\n"
        f.write(header_line)
        written += len(header_line.encode("utf-8"))
        while written < target_bytes:
            offset = repeats * span
            chunk_lines = [f"{t_val + offset:.6f},{rest}\n" for t_val, rest in parsed_rows]
            block = "".join(chunk_lines)
            f.write(block)
            written += len(block.encode("utf-8"))
            repeats += 1
    return repeats, ref_ch


def run_local_bench(csv_path: pathlib.Path, ref_ch: dict) -> dict:
    """Measure bounded-memory streaming parse + RowBinary batch packing across the >=1 GB file."""
    size_bytes = csv_path.stat().st_size
    size_mb = size_bytes / 1e6

    tracemalloc.start()
    rss_before = _rss_mb()
    rss_peak = rss_before
    t_start = time.perf_counter()

    channels: dict[str, dict] = {}
    batch: list[tuple[uuid.UUID, np.ndarray, np.ndarray]] = []
    batch_rows = 0
    flushes = 0
    bytes_packed = 0
    t0_ns = None
    t1_ns = None
    total_samples = 0

    def flush_batch(items: list[tuple[uuid.UUID, np.ndarray, np.ndarray]], n: int):
        nonlocal flushes, bytes_packed, rss_peak
        rec = np.empty(n, dtype=[("c", "V16"), ("t", "<i8"), ("v", "<f8")])
        i = 0
        for cid, t, v in items:
            rec["c"][i:i + len(t)] = np.frombuffer(storage._ch_uuid(cid), dtype="V16")[0]
            rec["t"][i:i + len(t)], rec["v"][i:i + len(t)] = t, v
            i += len(t)
        raw = rec.tobytes()
        bytes_packed += len(raw)
        flushes += 1
        rss_peak = max(rss_peak, _rss_mb())

    for c in parsers.parse_stream(str(csv_path), "csv", chunk_rows=FLUSH_BATCH):
        ok = np.isfinite(c.v)
        t_ns, v = c.t_ns[ok], c.v[ok]
        if not len(v):
            continue
        info = channels.get(c.name)
        if info is None:
            info = {"id": uuid.uuid4(), "unit": c.unit, "count": 0,
                    "v_min": float(v.min()), "v_max": float(v.max()), "v_sum": 0.0}
            channels[c.name] = info
        else:
            info["v_min"] = min(info["v_min"], float(v.min()))
            info["v_max"] = max(info["v_max"], float(v.max()))
        info["count"] += len(v)
        info["v_sum"] += float(np.sum(v, dtype=np.float64))
        pos = 0
        while pos < len(v):
            take = min(len(v) - pos, FLUSH_BATCH - batch_rows)
            batch.append((info["id"], t_ns[pos:pos + take], v[pos:pos + take]))
            batch_rows += take
            pos += take
            if batch_rows >= FLUSH_BATCH:
                flush_batch(batch, batch_rows)
                batch, batch_rows = [], 0
        t0_ns = int(t_ns.min()) if t0_ns is None else min(t0_ns, int(t_ns.min()))
        t1_ns = int(t_ns.max()) if t1_ns is None else max(t1_ns, int(t_ns.max()))
        total_samples += len(v)

    if batch:
        flush_batch(batch, batch_rows)

    wall_s = time.perf_counter() - t_start
    _, py_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_peak = max(rss_peak, _rss_mb())

    # Verify exact stats match the single real recording
    for name, (rmin, rmax, rmean) in ref_ch.items():
        got = channels[name]
        got_mean = got["v_sum"] / got["count"]
        assert abs(got["v_min"] - rmin) < 1e-9, (name, got["v_min"], rmin)
        assert abs(got["v_max"] - rmax) < 1e-9, (name, got["v_max"], rmax)
        assert abs(got_mean - rmean) < 1e-6, (name, got_mean, rmean)

    return {
        "file_bytes": size_bytes,
        "file_mb": round(size_mb, 2),
        "channels": len(channels),
        "total_samples": total_samples,
        "flush_batch_samples": FLUSH_BATCH,
        "batch_flushes": flushes,
        "rowbinary_mb": round(bytes_packed / 1e6, 2),
        "wall_s": round(wall_s, 3),
        "throughput_mb_s": round(size_mb / wall_s, 2),
        "throughput_m_samples_s": round((total_samples / 1e6) / wall_s, 2),
        "peak_python_mb": round(py_peak / (1024 * 1024), 2),
        "rss_before_mb": round(rss_before, 2),
        "rss_peak_mb": round(rss_peak, 2),
        "rss_delta_mb": round(max(0.0, rss_peak - rss_before), 2),
        "t_start_ns": t0_ns,
        "t_end_ns": t1_ns,
        "within_2min_budget": wall_s < 120.0,
    }


def run_live_upload(csv_path: pathlib.Path) -> dict:
    """Optionally push the >=1 GB file through the live REDline stack via kc.py."""
    import urllib.request

    from kc import APP, call, login

    tok = login("lead", "demo-lead")
    code, prog = call(tok, "POST", "/programs", {"name": f"1GB Bench {time.strftime('%H:%M:%S')} {os.urandom(2).hex()}"})
    assert code == 201, prog
    boundary = "rl" + os.urandom(8).hex()
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{csv_path.name}\"\r\n"
            "Content-Type: text/csv\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    total_len = len(head) + csv_path.stat().st_size + len(tail)

    def stream_body():
        yield head
        with csv_path.open("rb") as f:
            while chunk := f.read(4 * 1024 * 1024):
                yield chunk
        yield tail

    t0 = time.perf_counter()
    req = urllib.request.Request(
        f"{APP}/api/programs/{prog['id']}/runs",
        data=stream_body(),
        method="POST",
        headers={
            "authorization": f"Bearer {tok}",
            "content-type": f"multipart/form-data; boundary={boundary}",
            "content-length": str(total_len),
        },
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        run = json.loads(r.read())
    while (st := call(tok, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
        time.sleep(0.5)
    wall_s = time.perf_counter() - t0
    assert st["status"] == "ready", st.get("error")
    return {"live_run_id": run["id"], "live_wall_s": round(wall_s, 2), "live_samples": st["sample_count"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target-mb", type=int, default=1024, help="Target file size in MiB (default: 1024 = 1 GiB)")
    ap.add_argument("--out", default="", help="Optional JSON output path")
    ap.add_argument("--live", action="store_true", help="Also upload and ingest into the running REDline stack")
    ap.add_argument("--keep-file", action="store_true", help="Keep generated 1 GB CSV instead of deleting on exit")
    args = ap.parse_args()

    target_bytes = args.target_mb * 1024 * 1024
    tmp_dir_ctx = None if args.keep_file else tempfile.TemporaryDirectory()
    work_dir = pathlib.Path(tmp_dir_ctx.name) if tmp_dir_ctx else pathlib.Path(tempfile.gettempdir())
    csv_path = work_dir / "real_imu_1gb.csv"
    try:
        t_build = time.perf_counter()
        repeats, ref_ch = build_real_1gb_csv(csv_path, target_bytes)
        build_s = time.perf_counter() - t_build
        res = run_local_bench(csv_path, ref_ch)
        summary = {
            "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "host": platform.platform(),
            "cpus": os.cpu_count(),
            "source_file": REAL_CSV.name,
            "repeats": repeats,
            "build_s": round(build_s, 2),
            **res,
        }
        if args.live:
            summary.update(run_live_upload(csv_path))
        print(
            f"1GB bench: {summary['file_mb']:.1f} MB ({summary['repeats']}x {REAL_CSV.name}), "
            f"{summary['total_samples']:,} samples across {summary['channels']} channels | "
            f"wall {summary['wall_s']:.2f} s ({summary['throughput_mb_s']:.1f} MB/s, "
            f"{summary['throughput_m_samples_s']:.2f} M samples/s) | "
            f"flushes={summary['batch_flushes']} | peak_py={summary['peak_python_mb']:.1f} MB | "
            f"rss_peak={summary['rss_peak_mb']:.1f} MB | rss_delta={summary['rss_delta_mb']:.1f} MB"
        )
        if args.out:
            pathlib.Path(args.out).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        raise SystemExit(0 if summary["within_2min_budget"] else 1)
    finally:
        if tmp_dir_ctx is not None:
            tmp_dir_ctx.cleanup()


if __name__ == "__main__":
    main()
