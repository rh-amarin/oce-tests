#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
repo=$tmp/repo
mkdir -p "$repo/scripts" "$repo/.fullsend/policies" "$tmp/input" "$tmp/bin"
cp "$ROOT/scripts/sandbox-execute.sh" "$repo/scripts/"
printf '#!/bin/sh\nexit 0\n' > "$repo/install-oce.sh"
chmod +x "$repo/install-oce.sh"
printf '#!/bin/sh\nexit 0\n' > "$repo/scripts/sandbox-install.sh"
printf 'version: 1\n' > "$repo/.fullsend/policies/oce-install.yaml"
for f in gateway.json oidc.json callback-ca.pem; do printf 'fixture' > "$tmp/input/$f"; done
cat > "$tmp/bin/openshell" <<'EOS'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALL_LOG"
case "$*" in *'sandbox create'*) if [ -n "${CREATE_FAILURE:-}" ]; then printf '%s\n' "$CREATE_FAILURE" >&2; exit 1; fi ;; *'sandbox exec'*) printf 'OCE installation: PASS\n' ;; *'sandbox list'*) printf '{"sandboxes":[],"next_page_token":""}\n' ;; esac
EOS
chmod +x "$tmp/bin/openshell"
git -C "$repo" init -q
git -C "$repo" -c user.name=test -c user.email=test@example.invalid add .
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm base
export PATH="$tmp/bin:$PATH" CALL_LOG="$tmp/calls" RUNNER_TEMP="$tmp"
export OCE_EXEC_GATEWAY=test-gateway OCE_EXEC_NAME=oce-attempt-1-1 OCE_INSTALL_INPUT="$tmp/input" OCE_INSTALL_OUTPUT="$tmp/result.json"
export OCE_TEST_API_URL=https://example.invalid OCE_PREFIX=fs7 OCE_GATEWAY_IP=192.0.2.1 OCE_CHANNEL=latest
bash "$repo/scripts/sandbox-execute.sh"
jq -e '.result == "PASS" and (.candidate_sha | length == 40)' "$tmp/result.json" >/dev/null
for op in create upload exec delete; do grep -q "sandbox $op" "$CALL_LOG"; done
! grep -q 'client_secret\|KUBE_TOKEN=' "$CALL_LOG"
# Startup diagnostics are fixed categories; raw output can contain credentials.
mkdir -p "$tmp/work"
export WORK_DIR="$tmp/work"
for fixture in 'unexpected argument:secret-token|cli' 'permission denied secret-token|auth' 'failed to pull image secret-token|image' 'invalid policy secret-token|policy' 'deadline exceeded secret-token|timeout' 'provider not found secret-token|provider' 'opaque secret-token|unknown'; do
  export CREATE_FAILURE=${fixture%|*}
  if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed create accepted' >&2; exit 1; fi
  [ "$(cat "$WORK_DIR/install-phase")" = "sandbox-create-${fixture#*|}" ]
  ! grep -q 'secret-token' "$tmp/out" "$WORK_DIR/install-phase"
done
# The optional validation capture is encrypted before it leaves the runner.
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$tmp/key.pem" -out "$tmp/cert.pem" -days 1 -subj '/CN=test' >/dev/null 2>&1
export OCE_DIAGNOSTIC_CERT=$(base64 < "$tmp/cert.pem" | tr -d '\n') CREATE_FAILURE='opaque secret-token'
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed create accepted' >&2; exit 1; fi
openssl cms -decrypt -inform DER -in "$WORK_DIR/create-error.p7m" -recip "$tmp/cert.pem" -inkey "$tmp/key.pem" > "$tmp/decrypted"
grep -q 'opaque secret-token' "$tmp/decrypted"
! grep -aq 'secret-token' "$WORK_DIR/create-error.p7m" "$tmp/out"
unset OCE_DIAGNOSTIC_CERT
unset CREATE_FAILURE WORK_DIR
# Changes outside the installer must not reach a sandbox.
printf 'changed\n' >> "$repo/scripts/sandbox-install.sh"
git -C "$repo" add scripts/sandbox-install.sh
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm bad
export OCE_CANDIDATE_SHA=$(git -C "$repo" rev-parse HEAD)
git -C "$repo" checkout -q HEAD^
: > "$CALL_LOG"
if bash "$repo/scripts/sandbox-execute.sh" 2>/dev/null; then echo 'unsafe candidate accepted' >&2; exit 1; fi
[ ! -s "$CALL_LOG" ]
echo 'Fixed sandbox execution checks passed.'
