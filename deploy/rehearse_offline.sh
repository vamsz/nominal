#!/bin/sh
# Offline install rehearsal: the shipped bundle on a clean Linux box with NO network and a LUKS-encrypted Docker root.
#
#   sh deploy/rehearse_offline.sh [BUNDLE_DIR]      (from the repo root; builds the bundle if BUNDLE_DIR is missing)
#
# The "box" is a fresh Docker-in-Docker container started with --network none: nothing can be downloaded, so any
# image the bundle forgot, any CDN asset, any runtime pull fails the rehearsal. Inside it, a loop file is formatted
# with LUKS and mounted as /var/lib/docker before dockerd starts, so install.sh's encryption check must pass on its
# own (no REDLINE_ALLOW_UNENCRYPTED). Then: install.sh, HTTPS + sign-in through the site address with the generated
# certificate, a real PX4 log imported and parsed, and a backup created and restore-drilled, all offline.
set -eu

if [ "${1:-}" = "--in-box" ]; then
  # ---------------------------------------------------------------- inside the box (no network)
  step() { echo "== [box] $*"; }
  grep -qw "$(hostname)" /etc/hosts || echo "127.0.0.1 $(hostname)" >> /etc/hosts  # the site name, no DNS here
  step "network: $(ip -o link 2>/dev/null | awk -F': ' '{print $2}' | tr '\n' ' ')(no route out)"
  if wget -q -T 5 -O /dev/null https://registry-1.docker.io/v2/ 2>/dev/null; then echo "box has internet" >&2; exit 1; fi
  step "encrypted disk: LUKS2 on a 60 GB sparse loop file, mounted as /var/lib/docker"
  truncate -s 60G /luks.img
  loop=$(losetup -f --show /luks.img)
  # the loop + dm-crypt devices live in the host kernel, not the box: release them however the rehearsal ends
  trap 'set +e; docker compose -p redline -f /opt/redline/docker-compose.yml down >/dev/null 2>&1; pkill dockerd; sleep 5;
        umount -l /var/lib/docker; cryptsetup close redline-data; losetup -d "$loop"' EXIT
  printf 'rehearsal-passphrase' | cryptsetup luksFormat --batch-mode --type luks2 "$loop" -
  printf 'rehearsal-passphrase' | cryptsetup open "$loop" redline-data -
  mkfs.ext4 -q /dev/mapper/redline-data
  mkdir -p /var/lib/docker && mount /dev/mapper/redline-data /var/lib/docker
  step "starting dockerd"
  dockerd-entrypoint.sh dockerd >/var/log/dockerd.log 2>&1 &
  for _ in $(seq 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
  docker info -f 'docker {{.ServerVersion}}, root {{.DockerRootDir}}, images {{.Images}}'
  step "copying the bundle from read-only media"
  cp -r /media/bundle /opt/redline
  cd /opt/redline
  start=$(date +%s)
  sh install.sh
  step "install took $(( $(date +%s) - start )) s"
  host=$(hostname)
  docker cp redline-web-1:/etc/nginx/tls/tls.crt /tmp/site.crt
  export SSL_CERT_FILE=/tmp/site.crt REDLINE_URL="https://$host:3443"
  step "HTTP redirects to HTTPS: $(curl -s -o /dev/null -w '%{http_code} -> %{redirect_url}' "http://$host:3000/")"
  step "HTTPS with the site certificate: $(curl -s --cacert /tmp/site.crt -o /dev/null -w '%{http_code}' "https://$host:3443/")"
  python3 - <<'PY'
import sys, time
sys.path.insert(0, "/opt/redline")
from kc import call, login
tok = login("lead", "demo-lead")
code, prog = call(tok, "POST", "/programs", {"name": "Offline rehearsal"})
assert code == 201, prog
import os, urllib.request
path = "/media/testdata/px4_v6x_hexa_flight.ulg"
b = "rl" + os.urandom(8).hex()
body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"px4_v6x_hexa_flight.ulg\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n").encode() + open(path, "rb").read() + f"\r\n--{b}--\r\n".encode()
from kc import APP
req = urllib.request.Request(f"{APP}/api/programs/{prog['id']}/runs", data=body, method="POST",
                             headers={"authorization": f"Bearer {tok}", "content-type": f"multipart/form-data; boundary={b}"})
import json
run = json.load(urllib.request.urlopen(req))
while (st := call(tok, "GET", f"/runs/{run['id']}")[1])["status"] in ("queued", "parsing"):
    time.sleep(0.5)
assert st["status"] == "ready", st.get("error")
print(f"== [box] signed in over HTTPS, imported a real PX4 log: {len(st['channels'])} channels, "
      f"{st['sample_count']:,} samples, status {st['status']}")
PY
  step "backup + restore drill (offline)"
  python3 backup.py create /opt/backup >/tmp/backup.log 2>&1 || { tail -20 /tmp/backup.log; exit 1; }
  python3 backup.py drill /opt/backup >/tmp/drill.log 2>&1 || { tail -40 /tmp/drill.log; exit 1; }  # exits 1 unless every check passes
  grep -E '"(passed|ok|restore_seconds)"' /tmp/drill.log
  step "every container image came from the bundle: $(docker image ls -q | wc -l) images, pulls attempted: $(grep -c 'pull' /var/log/dockerd.log || true)"
  step "REHEARSAL PASSED"
  exit 0
fi

# -------------------------------------------------------------------- on the build machine
root=$(cd "$(dirname "$0")/.." && pwd)
bundle=${1:-$root/dist/redline-rehearsal}
[ -f "$bundle/install.sh" ] || python "$root/deploy/bundle.py" "$bundle"
[ -f "$bundle/redline.lic" ] || python "$root/deploy/licence.py" issue "Offline rehearsal" 2 50 > "$bundle/redline.lic"
echo "== building the clean box image (Docker-in-Docker + cryptsetup; this step uses the network, the box does not)"
docker build -q -t redline-rehearsal-box - <<'EOF'
FROM docker:27-dind
RUN apk add --no-cache cryptsetup e2fsprogs util-linux losetup lsblk findmnt curl python3
EOF
echo "== rehearsing in the box (--network none)"
MSYS_NO_PATHCONV=1 docker run --rm --privileged --network none --hostname redline-range \
  -v "$bundle:/media/bundle:ro" -v "$root/testdata/real:/media/testdata:ro" \
  -v "$root/deploy/rehearse_offline.sh:/rehearse.sh:ro" \
  --entrypoint sh redline-rehearsal-box /rehearse.sh --in-box
