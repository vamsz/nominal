#!/bin/sh
# First start: no certificate yet → generate a self-signed one so the site is never served without TLS.
# Replace /etc/nginx/tls/tls.crt and tls.key (the `tls` volume) with the site PKI certificate, then restart web.
set -eu
dir=/etc/nginx/tls
if [ -s "$dir/tls.crt" ] && [ -s "$dir/tls.key" ]; then
  if [ ! -r "$dir/tls.key" ]; then  # volume written by an older, root-run image
    echo "05-redline-tls.sh: $dir/tls.key is not readable by uid $(id -u); run once:" >&2
    echo "  docker run --rm -v redline_tls:/t alpine chown -R 101:101 /t" >&2
    exit 1
  fi
  exit 0
fi
host="${TLS_HOSTNAME:-localhost}"
mkdir -p "$dir"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 \
  -subj "/CN=$host/O=REDline self-signed" \
  -addext "subjectAltName=DNS:$host,DNS:localhost,IP:127.0.0.1" \
  -keyout "$dir/tls.key" -out "$dir/tls.crt" 2>/dev/null
chmod 600 "$dir/tls.key"
echo "05-redline-tls.sh: generated a self-signed certificate for $host; replace it with the site certificate"
