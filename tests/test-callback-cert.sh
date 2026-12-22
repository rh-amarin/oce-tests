#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/oce-callback-test.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/one" "$tmp/two" "$tmp/long" "$tmp/bad"
bash "$ROOT/scripts/make-callback-cert.sh" fs7-occ.example.test "$tmp/one"
bash "$ROOT/scripts/make-callback-cert.sh" fs7-occ.example.test "$tmp/two"
bash "$ROOT/scripts/make-callback-cert.sh" "fs7-occ.abcdefghijklmnopqrstuvwx.abcdefghijklmnopqrstuvwx.abcdefghijklmnopqrstuvwx.example.test" "$tmp/long"
openssl verify -CAfile "$tmp/one/tls.crt" "$tmp/one/tls.crt" >/dev/null
openssl x509 -in "$tmp/one/tls.crt" -noout -text | grep -q 'DNS:fs7-occ.example.test'
[ "$(openssl x509 -in "$tmp/one/tls.crt" -noout -pubkey)" != "$(openssl x509 -in "$tmp/two/tls.crt" -noout -pubkey)" ]
if bash "$ROOT/scripts/make-callback-cert.sh" 'bad;host' "$tmp/bad" 2>/dev/null; then
  echo 'invalid callback host was accepted' >&2; exit 1
fi
echo 'Callback certificate generation passed.'
