#!/usr/bin/env bash
# Trusted runner: seed secrets and launch the installer agent. Cleanup runs separately.
# The agent never gets the admin token. It gets a short-lived token of the narrow
# ServiceAccount "<prefix>-installer" (scripts/sandbox-identity.sh), which cannot
# read Secrets, exec into pods or mount the seeded Secrets in a workload.
# Cluster-wide work and everything that needs the EnMaaS key stay on the runner.
set -euo pipefail
set +x
umask 077
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${ISSUE:?}" "${WORK_DIR:?}" "${OCE_TEST_GW_DIR:?}" "${OCE_TEST_API_URL:?}" "${KUBECONFIG:?}" "${SA_FILE:?}" "${ENMAAS_API_KEY_FILE:?}"
case "$ISSUE" in *[!0-9]*|'') exit 2;; esac
export OCE_PREFIX="${OCE_TEST_PREFIX:-fs$ISSUE}" RUN_DIR="$WORK_DIR/run-dir"
case "$OCE_PREFIX" in fs*) digits=${OCE_PREFIX#fs} ;; *) exit 2;; esac
case "$digits" in ''|*[!0-9]*) exit 2;; esac
[ "${#OCE_PREFIX}" -le 16 ] || exit 2
[ -z "${OCE_SSO_USERS:-}" ] || { echo 'SSO user seeding is not supported in sandbox mode' >&2; exit 1; }
case "$OCE_TEST_API_URL" in https://c111-e.us-east.containers.cloud.ibm.com:31195) ;; *) echo 'unexpected Kubernetes API endpoint' >&2; exit 1;; esac
[ -z "${OCE_TEST_CA:-}" ] || { echo 'proxy mode requires the public API certificate and no pinned CA' >&2; exit 1; }
mkdir -p "$WORK_DIR" "$RUN_DIR" "$WORK_DIR/input"
phase() { printf '%s\n' "$1" > "$WORK_DIR/install-phase"; }
phase preflight
# Only the trusted runner reads cluster-wide network inventory. The installer
# receives exclusions, never the privileged kubeconfig or node objects.
kubectl --kubeconfig "$KUBECONFIG" --request-timeout=30s get network.config.openshift.io cluster -o json > "$WORK_DIR/network-inventory.json"
kubectl --kubeconfig "$KUBECONFIG" --request-timeout=30s get nodes -o json > "$WORK_DIR/node-inventory.json"
OCE_EXCLUDED_CIDRS=$(python3 -I "$ROOT/scripts/cluster-exclusions.py" "$WORK_DIR/network-inventory.json" "$WORK_DIR/node-inventory.json")
export OCE_EXCLUDED_CIDRS
rm -f "$WORK_DIR/network-inventory.json" "$WORK_DIR/node-inventory.json"
# Refuse to overwrite a previously kept or partially installed run.
for ns in "$OCE_PREFIX-system" "$OCE_PREFIX-db" "$OCE_PREFIX-bridge"; do
  existing=$(kubectl --kubeconfig "$KUBECONFIG" get ns "$ns" --ignore-not-found -o name) || { echo "could not check namespace $ns" >&2; exit 1; }
  if [ -n "$existing" ]; then
    echo "namespace $ns already exists; cleanup the earlier run before retrying" >&2; exit 1
  fi
done
: > "$WORK_DIR/owned-install"
export SA_DESCRIPTOR="$WORK_DIR/input/gateway.json"
# Runner-only copies: the agent's environment must not hold these.
RUNNER_ENMAAS_KEY_FILE=$ENMAAS_API_KEY_FILE
RUNNER_SA_FILE=$SA_FILE
phase seed
bash "$ROOT/scripts/seed-sandbox-secrets.sh"
# Custom builds are explicit, native-only and reusable across repair attempts.
if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
  [ "${OCE_TRUSTED_JOB:-}" = yes ] && [ "${OCE_NATIVE:-}" = true ] && [ "${OCE_PLANT_BUG:-no}" != yes ] || exit 1
  phase custom-build
  if [ ! -s "$WORK_DIR/custom-images.json" ]; then
    python3 -I "$ROOT/scripts/custom-build.py" build
  fi
  OCE_CONTROLLER_IMAGE=$(jq -er '.controller | select(test("^quay[.]io/amarin/oce-tests@sha256:[0-9a-f]{64}$"))' "$WORK_DIR/custom-images.json")
  OCE_RUNTIME_IMAGE=$(jq -er '.runtime | select(test("^quay[.]io/amarin/oce-tests@sha256:[0-9a-f]{64}$"))' "$WORK_DIR/custom-images.json")
  jq -e --arg sha "$OCE_COMMIT" '.source == "custom" and .revision == $sha' "$WORK_DIR/custom-images.json" >/dev/null
  export OCE_CONTROLLER_IMAGE OCE_RUNTIME_IMAGE
fi
# Resolve the OCE source on the runner (the cluster-wide objects of the chart come from it).
phase images
image_path=$PATH
if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
  mkdir -p "$WORK_DIR/custom-bin"
  cp "$ROOT/scripts/custom-skopeo.sh" "$WORK_DIR/custom-bin/skopeo"
  chmod 700 "$WORK_DIR/custom-bin/skopeo"
  image_path="$WORK_DIR/custom-bin:$PATH"
  for file in custom-images.json custom-controller.inspect.json custom-runtime.inspect.json; do
    [ -f "$WORK_DIR/$file" ] && [ ! -L "$WORK_DIR/$file" ]
    cp "$WORK_DIR/$file" "$WORK_DIR/input/$file"
  done
fi
OCE_CUSTOM_INSPECT_DIR="$WORK_DIR" PATH="$image_path" OCE_SANDBOX_MODE=no OCE_SOURCE_FROM_GITHUB=yes OCE_SKIP_OCC_BUILD=yes bash "$ROOT/install-oce.sh" images
cp "$RUN_DIR/versions.json" "$WORK_DIR/versions.json"
# Resolve image tags once on the trusted runner; every attempt receives the same pins.
export OCE_CONTROLLER_IMAGE OCE_RUNTIME_IMAGE
OCE_CONTROLLER_IMAGE=$(jq -er .oce.controller "$RUN_DIR/versions.json")
OCE_RUNTIME_IMAGE=$(jq -er .oce.runtime "$RUN_DIR/versions.json")
# Privileged helper scripts are pinned independently of the OCE release under test.
phase helpers
helper_commit=ee08dc441b6924fcf7fed2b7364f4f3482e6bee7
helper_git="$WORK_DIR/helper-git"
mkdir -p "$helper_git" "$WORK_DIR/helpers"
git -C "$helper_git" init -q
git -C "$helper_git" fetch -q --depth=1 https://github.com/openclaw/openclaw-enterprise.git "$helper_commit"
[ "$(git -C "$helper_git" rev-parse 'FETCH_HEAD^{commit}')" = "$helper_commit" ] || { echo 'trusted helper revision mismatch' >&2; exit 1; }
git -C "$helper_git" archive "$helper_commit" docs/snippets/openshell-quickstart deploy/helm/openclaw-enterprise | tar -xf - -C "$WORK_DIR/helpers"
export OCE_TRUSTED_HELPERS_DIR="$WORK_DIR/helpers/docs/snippets/openshell-quickstart"
export OCE_TRUSTED_CHART="$WORK_DIR/helpers/deploy/helm/openclaw-enterprise"
# Narrow identity: namespaces, node labels, SCC access, the admission guard, the chart's
# cluster-scoped objects, then a 2 hour token for the installer ServiceAccount only.
INSTALLER_TOKEN_FILE="$WORK_DIR/installer-token"
phase identity
TOKEN_FILE="$INSTALLER_TOKEN_FILE" bash "$ROOT/scripts/sandbox-identity.sh" prepare
phase chart-scope
bash "$ROOT/scripts/sandbox-identity.sh" chart-scope
phase identity-verify
bash "$ROOT/scripts/sandbox-identity.sh" verify "$INSTALLER_TOKEN_FILE"
# Keycloak credentials stay on the runner; only public OIDC settings cross over.
phase keycloak
OCE_SANDBOX_MODE=no OCE_NEW_KEYCLOAK_ONLY=yes bash "$ROOT/install-oce.sh" keycloak
install -m 600 "$RUN_DIR/keycloak/oidc.json" "$WORK_DIR/input/oidc.json"
gw_host=$(jq -er '.credential.gateway_endpoint | sub("^https://"; "") | split(":")[0]' "$SA_DESCRIPTOR")
export OCE_GATEWAY_IP
if [ "${OCE_TRUSTED_JOB:-}" != yes ]; then OCE_GATEWAY_IP=$(getent ahostsv4 "x--y.$gw_host" | awk 'NR==1 {print $1}'); fi
[ -n "$OCE_GATEWAY_IP" ] || { echo 'gateway wildcard DNS did not resolve' >&2; exit 1; }
while [ ! -e "$OCE_TEST_GW_DIR/ready" ]; do
  [ ! -e "$OCE_TEST_GW_DIR/failed" ] || { echo 'test gateway failed' >&2; exit 1; }
  sleep 5
done
gw=$(cat "$OCE_TEST_GW_DIR/name")
renew=
if [ "${OCE_TRUSTED_JOB:-}" != yes ]; then
  phase gateway-login-auth
  python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_TEST_GW_DIR/gateway.json" >/dev/null
  python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_TEST_GW_DIR/gateway.json" --loop 120 >/dev/null &
  renew=$!
fi
watch_pid=''
provider_created=no
profile_created=no
cleanup_provider() {
  rc=$?
  gateway_cleanup_failed=no
  if [ -n "${renew:-}" ]; then
    kill "$renew" 2>/dev/null || true
    wait "$renew" 2>/dev/null || true
  fi
  if [ -n "$watch_pid" ]; then
    if [ -n "${OCE_WATCH_STOP:-}" ]; then touch "$OCE_WATCH_STOP"; fi
    kill -TERM -- "-$watch_pid" 2>/dev/null || true
    wait "$watch_pid" 2>/dev/null || true
  fi
  rm -f "$INSTALLER_TOKEN_FILE"
  if [ "$provider_created" = yes ]; then
    openshell -g "$gw" provider delete oce-test-kube >/dev/null 2>&1 || gateway_cleanup_failed=yes
  fi
  if [ "$profile_created" = yes ]; then
    openshell -g "$gw" provider profile delete oce-test-kube >/dev/null 2>&1 || gateway_cleanup_failed=yes
  fi
  if [ "$gateway_cleanup_failed" = yes ]; then
    : > "$WORK_DIR/gateway-provider-cleanup-failed"
    rc=1
  fi
  exit "$rc"
}
trap cleanup_provider EXIT
if [ "${OCE_TRUSTED_JOB:-}" != yes ]; then
  phase gateway-login-profile
  openshell -g "$gw" provider profile import --file "$ROOT/.fullsend/profiles/oce-test-kube.yaml"
  profile_created=yes
  KUBE_TOKEN=$(cat "$INSTALLER_TOKEN_FILE")
  export KUBE_TOKEN
  provider_created=yes
  phase gateway-login-provider
  openshell -g "$gw" provider create --name oce-test-kube --type oce-test-kube --credential KUBE_TOKEN
  unset KUBE_TOKEN
fi
export OCE_INSTALL_INPUT="$WORK_DIR/input" OCE_INSTALL_OUTPUT="$WORK_DIR/agent-result.json"
export OCE_EXEC_GATEWAY="$gw" OCE_EXEC_NAME="oce-a-${GITHUB_RUN_ID:-local}-${OCE_ATTEMPT:-1}"
# This fixed command, not the Fullsend model, chooses the installer and verifies its hash.
unset KEYCLOAK_ADMIN_CLIENT_ID KEYCLOAK_ADMIN_CLIENT_SECRET ENMAAS_API_KEY_FILE SA_FILE
phase sandbox
export ENVOY_READY_FILE="$WORK_DIR/envoy-ready"
export OCE_WATCH_STOP="$WORK_DIR/stop-envoy"
rm -f "$ENVOY_READY_FILE" "$OCE_WATCH_STOP"
command -v setsid >/dev/null || { echo 'setsid is required for watcher cleanup' >&2; exit 1; }
setsid bash "$ROOT/scripts/sandbox-identity.sh" watch-envoy > "$WORK_DIR/envoy-watch.log" 2>&1 &
watch_pid=$!
if [ "${OCE_TRUSTED_JOB:-}" = yes ]; then
  phase sandbox-exec
  SA_FILE="$RUNNER_SA_FILE" python3 -I "$ROOT/scripts/gateway_job.py" install
else
  bash "$ROOT/scripts/sandbox-execute.sh"
fi
phase sandbox-envoy-ready
for _ in 1 2 3 4 5 6 7 8 9 10; do
  [ ! -s "$ENVOY_READY_FILE" ] || break
  kill -0 "$watch_pid" 2>/dev/null || break
  sleep 1
done
[ -s "$ENVOY_READY_FILE" ] || { echo 'test proxy identity was not established' >&2; exit 1; }
# Runner phase after the sandbox: the credential source with the EnMaaS key and the Agent,
# made with the runner's own token. The sandbox never sees the key or the seeded Secrets.
rm -f "$INSTALLER_TOKEN_FILE"
export ENMAAS_API_KEY_FILE=$RUNNER_ENMAAS_KEY_FILE SA_FILE=$RUNNER_SA_FILE OCE_SANDBOX_MODE=no
phase post-sandbox
bash "$ROOT/install-oce.sh" post-sandbox
if [ "${OCE_NATIVE:-}" = true ]; then
  # Verify the running API and worker pins before creating the credential.
  phase verify-deployments
  [ -z "${OCE_INFERENCE_PROXY_HOST:-}" ] || exit 1
  python3 -I "$ROOT/scripts/oce_verify_deployments.py"
  # Read the live installation only on the runner. A failed read or parse
  # must never be treated as evidence of a configuration defect.
  phase verify-model
  model_status=$(kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" get secret occ-installation-startup \
    -o json | jq -er '.data["installation.yaml"] | @base64d' | python3 -I "$ROOT/scripts/native_verification.py" model)
  if [ "$model_status" = model-config ]; then phase verify-model-mismatch; exit 1; fi
  [ "$model_status" = ok ] || exit 1
fi
phase model-source
bash "$ROOT/install-oce.sh" model-source
if [ "${OCE_NATIVE:-}" = true ]; then
  touch "$WORK_DIR/direct-model-ready"
  unset ENMAAS_API_KEY_FILE
fi
# Record only numeric counters, including when a turn returns the wrong reply.
agent_turn() {
  local rc=0
  bash "$ROOT/install-oce.sh" "$1" || rc=$?
  python3 -I "$ROOT/scripts/result_metadata.py" turn "$RUN_DIR/agent-result.json" >> "$WORK_DIR/usage.jsonl"
  return "$rc"
}
phase agent
agent_turn agent
# The agent result is not sufficient by itself: check the real deployment state.
phase verify-deployments
kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" rollout status deploy/openclaw-enterprise-api --timeout=60s >/dev/null
kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" rollout status deploy/openclaw-enterprise-worker --timeout=60s >/dev/null
python3 -I "$ROOT/scripts/oce_verify_deployments.py"
# A second fresh turn runs only through the trusted runner's pinned helpers.
phase verify-agent
rm -f "$RUN_DIR/agent-result.json"
challenge="OCE_READY_$(openssl rand -hex 24)"
OCE_VERIFY_TOKEN="$challenge" agent_turn chat >/dev/null
if [ "${OCE_NATIVE:-}" = true ]; then
  jq -e --arg expected "$challenge" '.outcome.status == "ok" and .outcome.terminalReply.text == $expected' "$RUN_DIR/agent-result.json" >/dev/null
  printf '%s' "$challenge" | sha256sum | cut -d' ' -f1 > "$WORK_DIR/challenge.sha256"
fi
phase complete
