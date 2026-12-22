#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/oce-seed-test.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/input"
cat > "$tmp/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_LOG"
case "$*" in
  *'config current-context'*) printf 'oce-test\n';;
  *'get ingresses.config.openshift.io cluster'*) printf 'apps.example.test';;
  *'create secret'*) printf '{}\n';;
  *'apply --server-side'*) cat >/dev/null;;
  *) :;;
esac
STUB
chmod +x "$tmp/bin/kubectl"
cat > "$tmp/sa.json" <<'JSON'
{"name":"test","gateway_id":"gw","gateway_name":"gw","credential":{"client_secret":"test-secret","gateway_endpoint":"https://gateway.test","token_endpoint":"https://auth.test","client_id":"id","audience":"aud"}}
JSON
export PATH="$tmp/bin:$PATH" STUB_LOG="$tmp/kubectl.log" KUBECONFIG="$tmp/kubeconfig" SA_FILE="$tmp/sa.json" OCE_PREFIX=fs7 SA_DESCRIPTOR="$tmp/input/gateway.json"
bash "$ROOT/scripts/seed-sandbox-secrets.sh" >/dev/null
[ -s "$tmp/input/gateway.json" ] && [ -s "$tmp/input/callback-ca.pem" ]
openssl x509 -in "$tmp/input/callback-ca.pem" -noout -text | grep -q 'DNS:fs7-occ.apps.example.test'
grep -q 'create secret tls occ-private-listener-tls' "$STUB_LOG"
if grep -E 'get secret|create secret generic oce-enmaas-seed' "$STUB_LOG" >/dev/null; then
  echo 'runner attempted to read or seed a shared secret' >&2; exit 1
fi
if grep -q 'test-secret' "$tmp/input/gateway.json"; then
  echo 'gateway descriptor includes the secret' >&2; exit 1
fi
echo 'Sandbox secret staging passed.'
