"""Backup + restore drill for a single-node / air-gapped REDline (Docker Compose).

    python deploy/backup.py create  [OUT_DIR]     Postgres (pg_dump -Fc) + ClickHouse samples (Native, zstd) +
                                                  every raw object (with SHA-256), manifest.json with counts + hashes
    python deploy/backup.py drill   BACKUP_DIR    restore into FRESH containers on an isolated network, then prove it:
                                                  raw files re-hashed, sample counts, audit log intact + append-only

Run `create` on a schedule (cron / systemd timer) and copy OUT_DIR off the box; run `drill` monthly — a backup that
was never restored is a hope, not a backup (ISO 27001 A.8.13). Reads secrets from deploy/.env, never prints them."""

import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ENV = dict(line.split("=", 1) for line in (HERE / ".env").read_text().splitlines() if "=" in line and not line.startswith("#"))
NET = "redline_default"
API_IMAGE = "redline-api:latest"
os.environ.setdefault("MSYS_NO_PATHCONV", "1")  # Git Bash on Windows must not rewrite container paths


def sh(cmd: list[str], out=None, inp=None) -> str:
    r = subprocess.run(cmd, stdout=out or subprocess.PIPE, stdin=inp, stderr=subprocess.PIPE)
    if r.returncode:
        sys.exit(f"failed: {' '.join(cmd[:6])}…\n{r.stderr.decode(errors='replace')[-800:]}")
    return r.stdout.decode(errors="replace") if out is None else ""


def sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def ch_q(container: str, q: str, password: str, out=None) -> str:
    return sh(["docker", "exec", container, "clickhouse-client", "--user", "redline", "--password", password, "-q", q], out)


def api_run(net: str, vol: pathlib.Path, env: dict, *args: str) -> dict:
    env = env | {"REDLINE_LICENSE": ENV.get("REDLINE_LICENSE", "")}  # release image refuses to start without it
    e = sum((["-e", f"{k}={v}"] for k, v in env.items()), [])
    # as the caller's uid on Linux: the image's own user cannot write a backup folder the operator owns
    me = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
    out = sh(["docker", "run", "--rm", "--network", net, "-v", f"{vol}:/backup", *me, *e, API_IMAGE, "python", "-m",
              "app.backup", *args])
    return json.loads(out.strip().splitlines()[-1])


def create(out: pathlib.Path):
    out.mkdir(parents=True, exist_ok=True)
    t = time.time()
    with open(out / "postgres.dump", "wb") as f:
        sh(["docker", "exec", "redline-postgres-1", "pg_dump", "-U", "redline", "-Fc", "redline"], out=f)
    pg = lambda q: sh(["docker", "exec", "redline-postgres-1", "psql", "-U", "redline", "-d", "redline", "-tAc", q]).strip()  # noqa: E731
    (out / "samples.sql").write_text(ch_q("redline-clickhouse-1", "SHOW CREATE TABLE samples FORMAT TSVRaw",
                                          ENV["CLICKHOUSE_PASSWORD"]), encoding="utf-8")
    dump = "/var/lib/clickhouse/user_files/redline_backup.native.zst"  # server-readable: counted from the file itself
    ch_q("redline-clickhouse-1", f"SELECT * FROM samples INTO OUTFILE '{dump}' TRUNCATE COMPRESSION 'zstd' FORMAT Native",
         ENV["CLICKHOUSE_PASSWORD"])
    per_run = dict(line.split("\t") for line in ch_q(  # the snapshot actually saved (live feeds keep writing meanwhile)
        "redline-clickhouse-1", "SELECT toString(run_id), count() FROM file('redline_backup.native.zst', 'Native') "
        "GROUP BY run_id FORMAT TSV", ENV["CLICKHOUSE_PASSWORD"]).strip().splitlines())
    sh(["docker", "cp", f"redline-clickhouse-1:{dump}", str(out / "samples.native.zst")])
    sh(["docker", "exec", "redline-clickhouse-1", "rm", "-f", dump])
    minio_env = {"MINIO_URL": "http://minio:9000", "MINIO_ROOT_USER": ENV["MINIO_ROOT_USER"],
                 "MINIO_ROOT_PASSWORD": ENV["MINIO_ROOT_PASSWORD"]}
    objs = api_run(NET, out, minio_env, "objects-dump", "/backup")
    manifest = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "seconds": round(time.time() - t, 1),
        "postgres": {"runs": int(pg("SELECT count(*) FROM runs")), "audit_rows": int(pg("SELECT count(*) FROM audit_log"))},
        "clickhouse": {"samples": sum(int(n) for n in per_run.values()), "per_run": {k: int(v) for k, v in per_run.items()}},
        "minio": objs,
        "files": {p.name: {"bytes": p.stat().st_size, "sha256": sha(p)}
                  for p in (out / "postgres.dump", out / "samples.native.zst", out / "objects.json")},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({**{k: manifest[k] for k in ("created", "seconds", "postgres", "minio")},
                      "samples": manifest["clickhouse"]["samples"]}))


def drill(src: pathlib.Path):
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    for name, f in manifest["files"].items():  # the backup itself first: bit rot in storage is a failed restore
        if sha(src / name) != f["sha256"]:
            sys.exit(f"backup file {name} is corrupted (SHA-256 mismatch)")
    net, pw = "redline-drill", "drill-" + os.urandom(6).hex()
    names = {"pg": "drill-postgres", "ch": "drill-clickhouse", "minio": "drill-minio"}
    subprocess.run(["docker", "rm", "-f", *names.values()], capture_output=True)
    subprocess.run(["docker", "network", "rm", net], capture_output=True)
    sh(["docker", "network", "create", net])
    t = time.time()
    try:
        sh(["docker", "run", "-d", "--name", names["pg"], "--network", net, "--network-alias", "postgres",
            "-e", "POSTGRES_USER=redline", "-e", f"POSTGRES_PASSWORD={pw}", "-e", "POSTGRES_DB=redline", "postgres:16"])
        sh(["docker", "run", "-d", "--name", names["ch"], "--network", net, "--network-alias", "clickhouse",
            "-e", "CLICKHOUSE_USER=redline", "-e", f"CLICKHOUSE_PASSWORD={pw}", "clickhouse/clickhouse-server:24.8"])
        sh(["docker", "run", "-d", "--name", names["minio"], "--network", net, "--network-alias", "minio",
            "-e", "MINIO_ROOT_USER=drill", "-e", f"MINIO_ROOT_PASSWORD={pw}", "cgr.dev/chainguard/minio:latest",
            "server", "/data"])
        for _ in range(60):  # wait for the fresh services
            ok_pg = subprocess.run(["docker", "exec", names["pg"], "pg_isready", "-U", "redline"], capture_output=True).returncode == 0
            ok_ch = subprocess.run(["docker", "exec", names["ch"], "clickhouse-client", "--user", "redline", "--password", pw,
                                    "-q", "SELECT 1"], capture_output=True).returncode == 0
            if ok_pg and ok_ch:
                break
            time.sleep(2)
        with open(src / "postgres.dump", "rb") as f:
            sh(["docker", "exec", "-i", names["pg"], "pg_restore", "-U", "redline", "-d", "redline", "--no-owner"], inp=f)
        ch_q(names["ch"], (src / "samples.sql").read_text(encoding="utf-8"), pw)
        sh(["docker", "cp", str(src / "samples.native.zst"), f"{names['ch']}:/tmp/samples.native.zst"])
        ch_q(names["ch"], "INSERT INTO samples FROM INFILE '/tmp/samples.native.zst' COMPRESSION 'zstd' FORMAT Native", pw)
        env = {"MINIO_URL": "http://minio:9000", "MINIO_ROOT_USER": "drill", "MINIO_ROOT_PASSWORD": pw,
               "DATABASE_URL": f"postgresql+psycopg://redline:{pw}@postgres:5432/redline",
               "CLICKHOUSE_URL": "http://clickhouse:8123", "CLICKHOUSE_USER": "redline", "CLICKHOUSE_PASSWORD": pw}
        api_run(net, src, env, "objects-restore", "/backup")
        report = api_run(net, src, env, "verify", "/backup")
        report["restore_seconds"] = round(time.time() - t, 1)
        report["backup_created"] = manifest["created"]
        print(json.dumps(report, indent=2))
        (src / "drill-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        sys.exit(0 if report["passed"] else 1)
    finally:
        subprocess.run(["docker", "rm", "-f", *names.values()], capture_output=True)
        subprocess.run(["docker", "network", "rm", net], capture_output=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "create":
        create(pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else HERE.parent / "backups" / time.strftime("%Y%m%d-%H%M%S")))
    elif cmd == "drill":
        drill(pathlib.Path(sys.argv[2]))
    else:
        sys.exit(__doc__)
