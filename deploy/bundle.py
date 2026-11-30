"""Offline install bundle for an air-gapped site: every container image + compose + realm + installer + edge agent,
with SHA-256 sums, so the target machine needs Docker and nothing from the internet.

    python deploy/bundle.py [OUT_DIR] [--images a,b] [--dry-run]

Carry OUT_DIR on approved media; on the target: `sh install.sh` (verifies every file, loads images, generates
secrets on first install, starts the stack)."""

import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
IMAGES = ["postgres:16", "quay.io/keycloak/keycloak:26.0", "clickhouse/clickhouse-server:24.8",
          "cgr.dev/chainguard/minio:latest", "redis:7", "redline-api:latest", "redline-worker:latest",
          "redline-live:latest", "redline-web:latest", "redline-edge:latest"]

INSTALL = r"""#!/bin/sh
# REDline offline installer: verify → load images → secrets (first install only) → start → wait healthy.
set -eu
cd "$(dirname "$0")"
echo "== verifying bundle (SHA-256)"
sha256sum -c SHA256SUMS
echo "== loading container images"
docker load -i images.tar
if [ ! -f .env ]; then
  echo "== first install: generating secrets into .env (keep it safe, never commit it)"
  rnd() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
  cat > .env <<EOF
POSTGRES_PASSWORD=$(rnd)
KEYCLOAK_ADMIN_PASSWORD=$(rnd)
MINIO_ROOT_USER=redline
MINIO_ROOT_PASSWORD=$(rnd)
CLICKHOUSE_PASSWORD=$(rnd)
KEYCLOAK_API_CLIENT_SECRET=$(rnd)
EOF
  chmod 600 .env
fi
echo "== starting"
docker compose -p redline -f docker-compose.yml up -d --no-build
for i in $(seq 1 90); do
  if docker compose -p redline exec -T api python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health/ready')" 2>/dev/null; then
    echo "== REDline is up: http://$(hostname):3000  (edge agent binary: ./redline-edge)"; exit 0
  fi
  sleep 2
done
echo "stack did not become ready; see: docker compose -p redline logs" >&2; exit 1
"""


def sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    images = IMAGES
    if "--images" in sys.argv:
        images = sys.argv[sys.argv.index("--images") + 1].split(",")
        args = [a for a in args if a != sys.argv[sys.argv.index("--images") + 1]]
    out = pathlib.Path(args[0] if args else HERE.parent / "dist" / f"redline-offline-{time.strftime('%Y%m%d')}")
    sizes = {}
    for img in images:
        r = subprocess.run(["docker", "image", "inspect", img, "--format", "{{.Size}}"], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"image {img} is not on this machine: build or pull it first")
        sizes[img] = int(r.stdout.strip())
    print(json.dumps({"images": {k: f"{v / 1e6:.0f} MB" for k, v in sizes.items()},
                      "uncompressed_total_mb": round(sum(sizes.values()) / 1e6)}))
    if dry:
        return
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["docker", "save", "-o", str(out / "images.tar"), *images], check=True)  # shared layers stored once
    for f in ("docker-compose.yml", "backup.py", "kc.py"):
        shutil.copy(HERE / f, out / f)
    shutil.copytree(HERE / "keycloak", out / "keycloak", dirs_exist_ok=True)
    if (HERE / "postgres").exists():
        shutil.copytree(HERE / "postgres", out / "postgres", dirs_exist_ok=True)
    compose = (out / "docker-compose.yml").read_text(encoding="utf-8")
    for svc in ("api", "worker", "live"):  # no source on site: run the shipped images
        compose = compose.replace("    build: ../api", f"    image: redline-{svc}:latest", 1)
    compose = compose.replace("    build: ../web", "    image: redline-web:latest")
    (out / "docker-compose.yml").write_text(compose, encoding="utf-8")
    (out / "install.sh").write_text(INSTALL, encoding="utf-8", newline="\n")
    if "redline-edge:latest" in images:
        cid = subprocess.run(["docker", "create", "redline-edge:latest"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["docker", "cp", f"{cid}:/usr/local/bin/redline-edge", str(out / "redline-edge")], check=True)
        subprocess.run(["docker", "rm", cid], capture_output=True)
    files = sorted(p for p in out.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (out / "SHA256SUMS").write_text("".join(f"{sha(p)}  {p.relative_to(out).as_posix()}\n" for p in files),
                                   encoding="utf-8", newline="\n")
    print(json.dumps({"bundle": str(out), "files": len(files) + 1,
                      "bytes": sum(p.stat().st_size for p in out.rglob("*") if p.is_file())}))


if __name__ == "__main__":
    main()
