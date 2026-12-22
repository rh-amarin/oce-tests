#!/usr/bin/env bash
# Generate a short-lived, per-run backend certificate for the callback Route.
# The private key never leaves the runner except as this install's TLS Secret.
set -euo pipefail
umask 077
[ "$#" = 2 ] || { echo 'usage: make-callback-cert.sh HOST OUTPUT_DIR' >&2; exit 2; }
host=$1 dir=$2
case "$host" in ''|*[!a-z0-9.-]*|.*|*.|*..*) echo 'invalid callback host' >&2; exit 2;; esac
[ "${#host}" -le 253 ] || { echo 'invalid callback host' >&2; exit 2; }
[ -d "$dir" ] && [ ! -e "$dir/tls.key" ] && [ ! -e "$dir/tls.crt" ] || { echo 'invalid certificate output directory' >&2; exit 2; }
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -sha256 \
  -subj "/CN=oce-test-callback" -addext "subjectAltName=DNS:$host" \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'extendedKeyUsage=serverAuth' \
  -keyout "$dir/tls.key" -out "$dir/tls.crt" >/dev/null 2>&1
chmod 600 "$dir/tls.key"
openssl verify -CAfile "$dir/tls.crt" "$dir/tls.crt" >/dev/null
