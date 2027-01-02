#!/usr/bin/env bash
# Execute a specific installer commit without giving an agent control over the test.
# The caller owns gateway provisioning, narrow Kubernetes credentials and cleanup.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${OCE_EXEC_GATEWAY:?}" "${OCE_EXEC_NAME:?}" "${OCE_INSTALL_INPUT:?}" "${OCE_INSTALL_OUTPUT:?}"
: "${OCE_TEST_API_URL:?}" "${OCE_PREFIX:?}" "${OCE_GATEWAY_IP:?}"
[ "$OCE_EXEC_GATEWAY" != oce-tests ] || { echo 'installer requires a separate test gateway' >&2; exit 1; }
base=$(git -C "$ROOT" rev-parse --verify 'HEAD^{commit}')
candidate=${OCE_CANDIDATE_SHA:-$base}
[[ "$candidate" =~ ^[0-9a-f]{40}$ ]] || { echo 'invalid candidate commit' >&2; exit 1; }
git -C "$ROOT" merge-base --is-ancestor "$base" "$candidate" || { echo 'candidate is not based on protected checkout' >&2; exit 1; }
if [ "$candidate" != "$base" ]; then
  changed=$(git -C "$ROOT" diff --no-renames --name-only "$base" "$candidate")
  [ "$changed" = install-oce.sh ] || { [ "${OCE_PLANT_BUG:-}" = yes ] && [ -z "$changed" ]; } || { echo 'candidate must change only install-oce.sh' >&2; exit 1; }
  old=$(git -C "$ROOT" ls-tree "$base" -- install-oce.sh | cut -d ' ' -f 1)
  new=$(git -C "$ROOT" ls-tree "$candidate" -- install-oce.sh | cut -d ' ' -f 1)
  [ "$old" = "$new" ] && [ "$new" = 100755 ] || { echo 'candidate changed installer file mode' >&2; exit 1; }
fi
case "$OCE_EXEC_NAME" in oce-a-[a-z0-9-]*) ;; *) echo 'invalid sandbox name' >&2; exit 1;; esac
[ "${#OCE_EXEC_NAME}" -le 25 ] || { echo 'sandbox name exceeds OpenShell limit' >&2; exit 1; }
case "$OCE_PREFIX" in fs[0-9]*) ;; *) echo 'invalid install prefix' >&2; exit 1;; esac
for f in gateway.json oidc.json callback-ca.pem; do
  [ -f "$OCE_INSTALL_INPUT/$f" ] && [ ! -L "$OCE_INSTALL_INPUT/$f" ] || { echo 'missing sandbox input' >&2; exit 1; }
done
phase() { [ -z "${WORK_DIR:-}" ] || printf '%s\n' "$1" > "$WORK_DIR/install-phase"; }
phase sandbox-source
tmp=$(mktemp -d "${RUNNER_TEMP:-/tmp}/oce-exec.XXXXXXXX")
created=no
cleanup() {
  rc=$?
  if [ "$created" = yes ]; then
    if ! openshell -g "$OCE_EXEC_GATEWAY" --workspace default sandbox delete "$OCE_EXEC_NAME" >/dev/null 2>&1; then
      phase sandbox-cleanup-delete
      rc=1
    else
      # Do not retry when deletion or complete absence is uncertain.
      absent=no
      for _ in 1 2 3 4 5; do
        if openshell -g "$OCE_EXEC_GATEWAY" --workspace default sandbox list --page-size 100 -o json > "$tmp/list.json" 2>/dev/null &&
            jq -e --arg name "$OCE_EXEC_NAME" '(.sandboxes | type == "array") and ((.next_page_token // "") == "") and (all(.sandboxes[]; .name != $name))' "$tmp/list.json" >/dev/null; then
          absent=yes; break
        fi
        sleep 2
      done
      if [ "$absent" != yes ]; then phase sandbox-cleanup-unverified; rc=1; fi
    fi
  fi
  rm -rf "$tmp"
  exit "$rc"
}
trap cleanup EXIT
mkdir "$tmp/oce-workspace" "$tmp/oce-input"
git -C "$ROOT" archive "$candidate" | tar -xf - -C "$tmp/oce-workspace"
# Directory uploads preserve the source basename. Stage only the three
# approved inputs so their destination is exactly /tmp/oce-input.
for f in gateway.json oidc.json callback-ca.pem; do cp "$OCE_INSTALL_INPUT/$f" "$tmp/oce-input/$f"; done
if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
  for f in custom-images.json custom-controller.inspect.json custom-runtime.inspect.json; do
    [ -f "$OCE_INSTALL_INPUT/$f" ] && [ ! -L "$OCE_INSTALL_INPUT/$f" ]
    cp "$OCE_INSTALL_INPUT/$f" "$tmp/oce-input/$f"
  done
fi
# Reject any symlink, including ones hidden in the baseline checkout.
[ -z "$(find "$tmp/oce-workspace" -type l -print -quit)" ] || { echo 'source contains a symlink' >&2; exit 1; }
installer_sha=$(openssl dgst -sha256 -r "$tmp/oce-workspace/install-oce.sh" | cut -d ' ' -f 1)
image=$(cat "$ROOT/policies/installer-image")
# A failed or interrupted create may have reached the server; attempt cleanup.
created=yes
phase sandbox-create
if ! openshell -g "$OCE_EXEC_GATEWAY" --workspace default sandbox create --name "$OCE_EXEC_NAME" --from "$image" \
  --policy "$ROOT/.fullsend/policies/oce-install.yaml" --provider oce-test-kube --no-auto-providers \
  --no-tty --detach -- /bin/sleep 3600 >"$tmp/create.log" 2>&1; then
  # Only fixed categories leave this private file; never expose raw CLI output.
  if grep -Eiq 'unexpected argument|unknown (flag|option)|unrecognized (argument|option)' "$tmp/create.log"; then phase sandbox-create-cli
  elif grep -Eiq 'permission denied|unauthorized|forbidden|unauthenticated' "$tmp/create.log"; then phase sandbox-create-auth
  elif grep -Eiq 'imagepullbackoff|errimagepull|failed to pull image|manifest unknown|image.*not found' "$tmp/create.log"; then phase sandbox-create-image
  elif grep -Eiq 'invalid.*policy|policy.*(invalid|parse|denied)|failed to (parse|load).*policy' "$tmp/create.log"; then phase sandbox-create-policy
  elif grep -Eiq 'timed? out|deadline exceeded|timeout' "$tmp/create.log"; then phase sandbox-create-timeout
  elif grep -Eiq 'already exists|already in use' "$tmp/create.log"; then phase sandbox-create-conflict
  elif grep -Eiq 'provider.*(missing|not found|unknown)|no provider' "$tmp/create.log"; then phase sandbox-create-provider
  else phase sandbox-create-unknown; fi
  exit 1
fi
phase sandbox-upload-source
openshell -g "$OCE_EXEC_GATEWAY" --workspace default sandbox upload --no-git-ignore "$OCE_EXEC_NAME" "$tmp/oce-workspace" /sandbox >/dev/null
phase sandbox-upload-input
openshell -g "$OCE_EXEC_GATEWAY" --workspace default sandbox upload --no-git-ignore "$OCE_EXEC_NAME" "$tmp/oce-input" /tmp >/dev/null
args=()
for key in OCE_TEST_API_URL OCE_PREFIX OCE_GATEWAY_IP OCE_CHANNEL OCE_COMMIT OCE_CUSTOM_BUILD OCE_CONTROLLER_IMAGE OCE_RUNTIME_IMAGE OCE_INFERENCE_PROXY_HOST OCE_EXCLUDED_CIDRS ENVOY_VERSION KEYCLOAK_URL KEYCLOAK_REALM; do
  value=${!key:-}
  [ -z "$value" ] || args+=(--env "$key=$value")
done
args+=(--env FULLSEND_OUTPUT_DIR=/tmp/oce-output --env GOPATH=/sandbox/go --env GOCACHE=/sandbox/.cache/go-build)
phase sandbox-exec
rc=0
# Bound captured output and do not expose sandbox-controlled logs in Actions.
(ulimit -f 2048; openshell -g "$OCE_EXEC_GATEWAY" --workspace default sandbox exec --no-login-shell --no-tty \
  --workdir /sandbox --timeout 2700 "${args[@]}" "$OCE_EXEC_NAME" -- /bin/sh -c \
  'set -eu; printf "OCE_SANDBOX: entered\\n"; cd /sandbox/oce-workspace || { printf "OCE_SANDBOX: missing-workspace\\n"; exit 1; }; test -f install-oce.sh || { printf "OCE_SANDBOX: missing-installer\\n"; exit 1; }; command -v sha256sum >/dev/null || { printf "OCE_SANDBOX: missing-hash-tool\\n"; exit 1; }; actual=$(sha256sum install-oce.sh); test "${actual%% *}" = "$1" || { printf "OCE_SANDBOX: hash-mismatch\\n"; exit 1; }; printf "OCE_SANDBOX: verified\\n"; exec bash scripts/sandbox-install.sh' \
  oce-test "$installer_sha") >"$tmp/output" 2>"$tmp/exec-error" || rc=$?
if [ "$rc" != 0 ]; then
  if grep -qx 'OCE_SANDBOX: missing-KUBE_TOKEN' "$tmp/output"; then phase sandbox-exec-credential
  elif grep -Eq '^OCE_SANDBOX: missing-(OCE_TEST_API_URL|OCE_PREFIX|OCE_GATEWAY_IP|FULLSEND_OUTPUT_DIR)$' "$tmp/output"; then phase sandbox-exec-environment
  elif grep -qx 'OCE_SANDBOX: missing-workspace' "$tmp/output"; then phase sandbox-exec-workspace
  elif grep -qx 'OCE_SANDBOX: missing-installer' "$tmp/output"; then phase sandbox-exec-source
  elif grep -qx 'OCE_SANDBOX: missing-hash-tool' "$tmp/output"; then phase sandbox-exec-hash-tool
  elif grep -qx 'OCE_SANDBOX: hash-mismatch' "$tmp/output"; then phase sandbox-exec-hash-mismatch
  elif ! grep -qx 'OCE_SANDBOX: entered' "$tmp/output"; then
    if grep -Eiq 'unexpected argument|unknown (flag|option)|unrecognized (argument|option)' "$tmp/exec-error"; then phase sandbox-exec-cli
    elif grep -Eiq 'permission denied|unauthorized|forbidden|unauthenticated' "$tmp/exec-error"; then phase sandbox-exec-auth
    elif grep -Eiq 'timed? out|deadline exceeded|timeout' "$tmp/exec-error"; then phase sandbox-exec-timeout
    else phase sandbox-exec-entry; fi
  elif ! grep -qx 'OCE_SANDBOX: verified' "$tmp/output"; then phase sandbox-exec-verify
  elif ! grep -qx 'OCE_SANDBOX: ready' "$tmp/output"; then phase sandbox-exec-setup
  elif grep -qx 'OCE installation: FAIL' "$tmp/output"; then phase sandbox-exec-preflight
  else phase sandbox-exec-installer; fi
fi
if [ "$rc" = 0 ]; then phase sandbox-result; fi
step=$(sed -nE 's/^OCE installation: FAIL \(failed step: ([a-z0-9-]+)\)$/\1/p' "$tmp/output" | tail -n 1)
case "$step" in ''|images|postgres|keycloak|callback-prepare|render|install|worker|tenant|model|callback|console|bridge|harness|agent|agent-routes|oidc|oidc-users) ;; *) step=unknown ;; esac
category=$(sed -nE 's/^OCE_DIAGNOSTIC: (permission|missing-resource|template|timeout|network|unknown)$/\1/p' "$tmp/output" | tail -n 1)
detail=$(sed -nE 's/^OCE_INSTALL_DETAIL: ((unknown|preflight|startup-secret|dns-policy|dns-service|dns-vip-policy|helm-setup|bootstrap-secret|helm-install|api-rollout) (unknown|secret-guard|security-context|kubernetes-rbac|permission-denied|forbidden|unauthorized) (unknown|get|list|watch|create|update|patch|delete) (unknown|secrets|configmaps|pods|deployments|services|serviceaccounts|networkpolicies|roles|rolebindings|clusterroles|clusterrolebindings|securitycontextconstraints|jobs|persistentvolumeclaims|events))$/\1/p' "$tmp/output" | tail -n 1)
result=INCONCLUSIVE
if [ "$rc" = 0 ]; then
  result=PASS
elif [ -n "$step" ] && [ "$step" != unknown ]; then
  # The fixed entrypoint emitted its final failure marker.
  result=FAIL
fi
jq -n --arg result "$result" --arg step "$step" --arg candidate "$candidate" --argjson rc "$rc" --arg category "$category" --arg detail "$detail" \
  '{result:$result,exit_code:$rc,failed_step:$step,candidate_sha:$candidate,failure_category:$category} + (if $step == "install" and $detail != "" then {install_detail:$detail} else {} end)' > "$OCE_INSTALL_OUTPUT"
if [ "$result" = PASS ]; then phase sandbox-cleanup; fi
[ "$result" = PASS ]
