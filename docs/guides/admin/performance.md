# Performance

Measured numbers on real data, how they were measured, and how to size a server.

**For:** administrators sizing hardware, and anyone asked "how fast is it?".

## Budgets and results

| Measure | Budget | Result | How measured |
|---|---|---|---|
| Ingest 1 GB of ULog | < 2 min on 8 cores | **65.3 s** | 4 genuine PX4 Flight Review logs (2-hour flights, 4 airframes), 1,249 MB, 285 M samples, uploaded together; worker limited to 8 CPUs |
| Ingest one 314 MB ULog | n/a | 30.5 s | Same harness, one file (a single 1 GB file at this rate: about 97 s) |
| Plot query at any zoom, 16 concurrent users | < 300 ms | **p95 201 ms**, p99 263 ms, 161 queries/s, 0 errors | Real Pixhawk 6X flight, random windows from full run to 0.1 % |
| Plot query, single user | < 300 ms | p95 50 ms | Same |
| File to first plot | < 30 s | Seconds for typical flight logs (a 4 MB log parses in about 1.5 s) | Import page |
| Backup / restore drill | n/a | 55 s / 79 s for 1.5 GB raw and 185 M samples | `deploy/backup.py` |

Results are stored with the code: `docs/bench-ulog-1gb.json`, `docs/loadtest-results.json`, `docs/restore-drill.json`.

## Reproduce

```sh
python deploy/bench_ulog.py   # downloads the 4 logs once (SHA-256 pinned), then measures
python deploy/loadtest.py     # plot query latency under concurrency
```

## How ingest scales

- Each import runs in its own process; four imports run in parallel by default. Throughput scales with cores until
  ClickHouse insert bandwidth becomes the limit.
- Within one import, ClickHouse inserts run on 4 threads while the file is still being parsed, and ULog metadata
  comes from the same read as the samples (the file is read once).
- Memory per import is bounded: the worker flushes every 500,000 samples (about 16 MB).

## Sizing

| Deployment | CPU | RAM | Disk | GPU (AI Analyst) |
|---|---|---|---|---|
| Laptop at the range | 8 cores | 16 GB | 500 GB SSD | 8 GB, optional |
| Program server | 16 cores | 64 GB | 4 TB NVMe | 24–48 GB recommended |
| Org-wide (Kubernetes) | per node 16+ cores | 64–128 GB | ClickHouse and MinIO on dedicated volumes | dedicated inference node |

**Disk.** Raw files are kept forever, and parsed samples are stored in ClickHouse next to them. Measured on a real
lab server: 4.4 GB of raw files produced 7.3 GiB of compressed samples (857 M samples, about 9 bytes each). The samples
table now uses time-series codecs (DoubleDelta for timestamps, Gorilla for values, then ZSTD), measured 41 % smaller
on a real 104 M-sample run (902 to 535 MiB). Plan for **raw size × 2.5**; data written before the upgrade shrinks after
`OPTIMIZE TABLE samples FINAL` (see [Install and operate](install-operate.md#common-operations)).
