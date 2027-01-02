#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
repo=$tmp/repo
mkdir -p "$repo/scripts" "$repo/.fullsend/policies" "$tmp/input" "$tmp/bin"
mkdir "$repo/policies"
cp "$ROOT/policies/installer-image" "$repo/policies/"
cp "$ROOT/scripts/sandbox-execute.sh" "$repo/scripts/"
printf '#!/bin/sh\nexit 0\n' > "$repo/install-oce.sh"
chmod +x "$repo/install-oce.sh"
printf '#!/bin/sh\nexit 0\n' > "$repo/scripts/sandbox-install.sh"
printf 'version: 1\n' > "$repo/.fullsend/policies/oce-install.yaml"
for f in gateway.json oidc.json callback-ca.pem; do printf 'fixture' > "$tmp/input/$f"; done
cat > "$tmp/bin/openshell" <<'EOS'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALL_LOG"
case "$*" in *'sandbox create'*) if [ -n "${CREATE_FAILURE:-}" ]; then printf '%s\n' "$CREATE_FAILURE" >&2; exit 1; fi ;; *'sandbox exec'*) if [ -n "${EXEC_FAILURE:-}" ]; then printf '%b\n' "$EXEC_FAILURE"; exit 1; fi; printf 'OCE installation: PASS\n' ;; *'sandbox delete'*) [ "${DELETE_FAILURE:-no}" != yes ] || exit 1 ;; *'sandbox list'*) [ "${LIST_FAILURE:-no}" != yes ] || exit 1; printf '{"sandboxes":[],"next_page_token":""}\n' ;; esac
EOS
chmod +x "$tmp/bin/openshell"
git -C "$repo" init -q
git -C "$repo" -c user.name=test -c user.email=test@example.invalid add .
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm base
export PATH="$tmp/bin:$PATH" CALL_LOG="$tmp/calls" RUNNER_TEMP="$tmp"
export OCE_EXEC_GATEWAY=test-gateway OCE_EXEC_NAME=oce-a-51304676269-1 OCE_INSTALL_INPUT="$tmp/input" OCE_INSTALL_OUTPUT="$tmp/result.json"
export OCE_TEST_API_URL=https://example.invalid OCE_PREFIX=fs7 OCE_GATEWAY_IP=192.0.2.1 OCE_CHANNEL=latest OCE_EXCLUDED_CIDRS='["192.0.2.0/24"]'
bash "$repo/scripts/sandbox-execute.sh"
jq -e '.result == "PASS" and (.candidate_sha | length == 40)' "$tmp/result.json" >/dev/null
for op in create upload exec delete; do grep -q "sandbox $op" "$CALL_LOG"; done
grep -q 'OCE_EXCLUDED_CIDRS=' "$CALL_LOG"
# OpenShell preserves each uploaded directory's basename beneath its destination.
grep -Eq 'sandbox upload --no-git-ignore oce-a-51304676269-1 .*/oce-workspace /sandbox$' "$CALL_LOG"
grep -Eq 'sandbox upload --no-git-ignore oce-a-51304676269-1 .*/oce-input /tmp$' "$CALL_LOG"
! grep -q 'client_secret\|KUBE_TOKEN=' "$CALL_LOG"
# Reject names beyond the server's 25-character limit before calling OpenShell.
export OCE_EXEC_NAME=oce-a-123456789012345678-1
: > "$CALL_LOG"
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'overlong sandbox name accepted' >&2; exit 1; fi
[ ! -s "$CALL_LOG" ]
grep -q 'sandbox name exceeds OpenShell limit' "$tmp/out"
export OCE_EXEC_NAME=oce-a-51304676269-1
# Startup diagnostics are fixed categories; raw output can contain credentials.
mkdir -p "$tmp/work"
export WORK_DIR="$tmp/work"
for fixture in 'unexpected argument:secret-token|cli' 'permission denied secret-token|auth' 'failed to pull image secret-token|image' 'invalid policy secret-token|policy' 'deadline exceeded secret-token|timeout' 'provider not found secret-token|provider' 'opaque secret-token|unknown'; do
  export CREATE_FAILURE=${fixture%|*}
  if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed create accepted' >&2; exit 1; fi
  [ "$(cat "$WORK_DIR/install-phase")" = "sandbox-create-${fixture#*|}" ]
  ! grep -q 'secret-token' "$tmp/out" "$WORK_DIR/install-phase"
done
unset CREATE_FAILURE
for fixture in 'OCE_SANDBOX: missing-KUBE_TOKEN|credential' 'OCE_SANDBOX: missing-OCE_PREFIX|environment' 'opaque secret-token|entry' 'OCE_SANDBOX: entered\nOCE_SANDBOX: missing-workspace|workspace' 'OCE_SANDBOX: entered\nOCE_SANDBOX: missing-installer|source' 'OCE_SANDBOX: entered\nOCE_SANDBOX: hash-mismatch|hash-mismatch' 'OCE_SANDBOX: entered\nOCE_SANDBOX: verified|setup' 'OCE_SANDBOX: entered\nOCE_SANDBOX: verified\nOCE_SANDBOX: ready\nOCE installation: FAIL|preflight'; do
  export EXEC_FAILURE=${fixture%|*}
  if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed exec accepted' >&2; exit 1; fi
  [ "$(cat "$WORK_DIR/install-phase")" = "sandbox-exec-${fixture#*|}" ]
  jq -e '.result == "INCONCLUSIVE"' "$OCE_INSTALL_OUTPUT" >/dev/null
  ! grep -q 'secret-token' "$tmp/out" "$WORK_DIR/install-phase"
done
export EXEC_FAILURE='OCE_SANDBOX: entered\nOCE_SANDBOX: verified\nOCE_SANDBOX: ready\nOCE_DIAGNOSTIC: permission\nOCE installation: FAIL (failed step: render)'
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed installer accepted' >&2; exit 1; fi
jq -e '.result == "FAIL" and .failed_step == "render" and .failure_category == "permission"' "$OCE_INSTALL_OUTPUT" >/dev/null
export EXEC_FAILURE='OCE_SANDBOX: entered\nOCE_SANDBOX: verified\nOCE_SANDBOX: ready\nOCE_DIAGNOSTIC: permission\nOCE_INSTALL_DETAIL: helm-install kubernetes-rbac create secrets\nOCE installation: FAIL (failed step: install)'
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed installer accepted' >&2; exit 1; fi
jq -e '.install_detail == "helm-install kubernetes-rbac create secrets"' "$OCE_INSTALL_OUTPUT" >/dev/null
export EXEC_FAILURE='OCE_SANDBOX: entered\nOCE_SANDBOX: verified\nOCE_SANDBOX: ready\nOCE_DIAGNOSTIC: permission\nOCE_INSTALL_DETAIL: helm-install kubernetes-rbac create secret-token\nOCE installation: FAIL (failed step: install)'
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed installer accepted' >&2; exit 1; fi
jq -e 'has("install_detail") | not' "$OCE_INSTALL_OUTPUT" >/dev/null
! grep -q 'secret-token' "$OCE_INSTALL_OUTPUT"
unset EXEC_FAILURE
export DELETE_FAILURE=yes
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'failed sandbox deletion accepted' >&2; exit 1; fi
[ "$(cat "$WORK_DIR/install-phase")" = sandbox-cleanup-delete ]
unset DELETE_FAILURE
printf '#!/usr/bin/env bash\nexit 0\n' > "$tmp/bin/sleep"; chmod +x "$tmp/bin/sleep"
export LIST_FAILURE=yes
if bash "$repo/scripts/sandbox-execute.sh" > "$tmp/out" 2>&1; then echo 'unverified sandbox deletion accepted' >&2; exit 1; fi
[ "$(cat "$WORK_DIR/install-phase")" = sandbox-cleanup-unverified ]
unset LIST_FAILURE WORK_DIR
rm "$tmp/bin/sleep"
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
