#!/usr/bin/env bash
# Trusted runner: seed secrets and launch the installer agent. Cleanup runs separately.
set -euo pipefail
set +x
umask 077
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${ISSUE:?}" "${WORK_DIR:?}" "${OCE_GW_DIR:?}" "${OCE_TEST_API_URL:?}" "${KUBECONFIG:?}" "${SA_FILE:?}" "${ENMAAS_API_KEY_FILE:?}"
case "$ISSUE" in *[!0-9]*|'') exit 2;; esac
export OCE_PREFIX="${OCE_TEST_PREFIX:-fs$ISSUE}" RUN_DIR="$WORK_DIR/run-dir"
case "$OCE_PREFIX" in fs*) digits=${OCE_PREFIX#fs} ;; *) exit 2;; esac
case "$digits" in ''|*[!0-9]*) exit 2;; esac
[ "${#OCE_PREFIX}" -le 16 ] || exit 2
[ -z "${OCE_SSO_USERS:-}" ] || { echo 'SSO user seeding is not supported in sandbox mode' >&2; exit 1; }
case "$OCE_TEST_API_URL" in https://c111-e.us-east.containers.cloud.ibm.com:31195) ;; *) echo 'unexpected Kubernetes API endpoint' >&2; exit 1;; esac
[ -z "${OCE_TEST_CA:-}" ] || { echo 'proxy mode requires the public API certificate and no pinned CA' >&2; exit 1; }
mkdir -p "$WORK_DIR" "$RUN_DIR" "$WORK_DIR/input"
# Refuse to overwrite a previously kept or partially installed run.
for ns in "$OCE_PREFIX-system" "$OCE_PREFIX-db" "$OCE_PREFIX-bridge"; do
  existing=$(kubectl --kubeconfig "$KUBECONFIG" get ns "$ns" --ignore-not-found -o name) || { echo "could not check namespace $ns" >&2; exit 1; }
  if [ -n "$existing" ]; then
    echo "namespace $ns already exists; cleanup the earlier run before retrying" >&2; exit 1
  fi
done
: > "$WORK_DIR/owned-install"
export SA_DESCRIPTOR="$WORK_DIR/input/gateway.json"
bash "$ROOT/scripts/seed-sandbox-secrets.sh"
# Keycloak credentials stay on the runner; only public OIDC settings cross over.
OCE_SANDBOX_MODE=no OCE_NEW_KEYCLOAK_ONLY=yes bash "$ROOT/install-oce.sh" keycloak
install -m 600 "$RUN_DIR/keycloak/oidc.json" "$WORK_DIR/input/oidc.json"
gw_host=$(jq -er '.credential.gateway_endpoint | sub("^https://"; "") | split(":")[0]' "$SA_DESCRIPTOR")
export OCE_GATEWAY_IP
OCE_GATEWAY_IP=$(getent ahostsv4 "x--y.$gw_host" | awk 'NR==1 {print $1}')
[ -n "$OCE_GATEWAY_IP" ] || { echo 'gateway wildcard DNS did not resolve' >&2; exit 1; }
while [ ! -e "$OCE_GW_DIR/ready" ]; do
  [ ! -e "$OCE_GW_DIR/failed" ] || { echo 'installer gateway failed' >&2; exit 1; }
  sleep 5
done
gw=$(cat "$OCE_GW_DIR/name")
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" >/dev/null
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" --loop 120 >/dev/null &
renew=$!
trap 'kill "$renew" 2>/dev/null || true' EXIT
openshell -g "$gw" provider profile import --file "$ROOT/.fullsend/profiles/oce-test-kube.yaml"
KUBE_TOKEN=$(cat "$(dirname "$KUBECONFIG")/oce-test-token")
export KUBE_TOKEN
openshell -g "$gw" provider create --name oce-test-kube --type oce-test-kube --credential KUBE_TOKEN
unset KUBE_TOKEN
export OCE_INSTALL_INPUT="$WORK_DIR/input" OCE_INSTALL_OUTPUT="$WORK_DIR/agent-result.json"
# Fullsend requires a credential file in CI; the real Vertex key is on the gateway.
printf '{"type":"service_account","note":"gateway provider"}\n' > "$WORK_DIR/vertex-placeholder.json"
export GOOGLE_APPLICATION_CREDENTIALS="$WORK_DIR/vertex-placeholder.json"
export OPENSHELL_GATEWAY="$gw" FULLSEND_GATEWAY_NAME="$gw"
unset KEYCLOAK_ADMIN_CLIENT_ID KEYCLOAK_ADMIN_CLIENT_SECRET ENMAAS_API_KEY_FILE SA_FILE
rc=0
fullsend run oce-install --fullsend-dir "$ROOT/.fullsend" --target-repo "$ROOT" || rc=$?
rm -f "$WORK_DIR/vertex-placeholder.json"
[ "$rc" -eq 0 ] && [ -s "$OCE_INSTALL_OUTPUT" ] && jq -e '.result == "PASS" and .exit_code == 0' "$OCE_INSTALL_OUTPUT" >/dev/null || exit 1
# The agent result is not sufficient by itself: check the real deployment state.
kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" rollout status deploy/openclaw-enterprise-api --timeout=60s >/dev/null
kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" rollout status deploy/openclaw-enterprise-worker --timeout=60s >/dev/null
