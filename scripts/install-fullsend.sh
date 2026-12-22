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
# Host-side OCE operator helpers must come from the protected checkout.
export OCE_TRUSTED_HELPERS=yes
: "${ISSUE:?}" "${WORK_DIR:?}" "${OCE_GW_DIR:?}" "${OCE_TEST_API_URL:?}" "${KUBECONFIG:?}" "${SA_FILE:?}" "${ENMAAS_API_KEY_FILE:?}"
case "$ISSUE" in *[!0-9]*|'') exit 2;; esac
export OCE_PREFIX="${OCE_TEST_PREFIX:-fs$ISSUE}" RUN_DIR="$WORK_DIR/run-dir"
case "$OCE_PREFIX" in fs*) digits=${OCE_PREFIX#fs} ;; *) exit 2;; esac
case "$digits" in ''|*[!0-9]*) exit 2;; esac
[ "${#OCE_PREFIX}" -le 16 ] || exit 2
[ -z "${OCE_SSO_USERS:-}" ] || { echo 'SSO user seeding is not supported in sandbox mode' >&2; exit 1; }
case "$OCE_TEST_API_URL" in https://c111-e.us-east.containers.cloud.ibm.com:31195) ;; *) echo 'unexpected Kubernetes API endpoint' >&2; exit 1;; esac
[ -z "${OCE_TEST_CA:-}" ] || { echo 'proxy mode requires the public API certificate and no pinned CA' >&2; exit 1; }
mkdir -p "$WORK_DIR"
# Only the sandbox receives a candidate checkout. Every privileged runner
# phase above and below uses ROOT, which must be the protected, clean checkout.
target_repo=$ROOT
if [ -n "${OCE_CANDIDATE_SHA:-}" ]; then
  : "${OCE_PROTECTED_SHA:?candidate requires the protected source revision}"
  [ "$(git -C "$ROOT" rev-parse HEAD)" = "$OCE_PROTECTED_SHA" ] || { echo 'protected checkout revision mismatch' >&2; exit 1; }
  [ -z "$(git -C "$ROOT" status --porcelain --untracked-files=all)" ] || { echo 'protected checkout is not clean' >&2; exit 1; }
  target_repo="$WORK_DIR/candidate"
  python3 -I "$ROOT/scripts/oce_candidate.py" "$ROOT" "$OCE_PROTECTED_SHA" "$OCE_CANDIDATE_SHA" "$target_repo"
  # The current Fullsend installer agent can modify its checkout before running
  # it. Until a deterministic executor enforces the tested commit, do not launch
  # a model-controlled candidate with cluster access or claim a verified result.
  echo 'candidate execution requires a deterministic protected executor' >&2
  exit 1
fi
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
# Runner-only copies: the agent's environment must not hold these.
RUNNER_ENMAAS_KEY_FILE=$ENMAAS_API_KEY_FILE
RUNNER_SA_FILE=$SA_FILE
bash "$ROOT/scripts/seed-sandbox-secrets.sh"
# Resolve the OCE source on the runner (the cluster-wide objects of the chart come from it).
OCE_SANDBOX_MODE=no OCE_SOURCE_FROM_GITHUB=yes OCE_SKIP_OCC_BUILD=yes bash "$ROOT/install-oce.sh" images
# Narrow identity: namespaces, node labels, SCC access, the admission guard, the chart's
# cluster-scoped objects, then a 2 hour token for the installer ServiceAccount only.
INSTALLER_TOKEN_FILE="$WORK_DIR/installer-token"
TOKEN_FILE="$INSTALLER_TOKEN_FILE" bash "$ROOT/scripts/sandbox-identity.sh" prepare
bash "$ROOT/scripts/sandbox-identity.sh" chart-scope
bash "$ROOT/scripts/sandbox-identity.sh" verify "$INSTALLER_TOKEN_FILE"
# Keycloak credentials stay on the runner; only public OIDC settings cross over.
OCE_SANDBOX_MODE=no OCE_NEW_KEYCLOAK_ONLY=yes bash "$ROOT/install-oce.sh" keycloak
install -m 600 "$RUN_DIR/keycloak/oidc.json" "$WORK_DIR/input/oidc.json"
gw_host=$(jq -er '.credential.gateway_endpoint | sub("^https://"; "") | split(":")[0]' "$SA_DESCRIPTOR")
export OCE_GATEWAY_IP
OCE_GATEWAY_IP=$(getent ahostsv4 "x--y.$gw_host" | awk 'NR==1 {print $1}')
[ -n "$OCE_GATEWAY_IP" ] || { echo 'gateway wildcard DNS did not resolve' >&2; exit 1; }
while [ ! -e "$OCE_GW_DIR/ready" ]; do
  [ ! -e "$OCE_GW_DIR/failed" ] || { echo 'fullsend gateway failed' >&2; exit 1; }
  sleep 5
done
gw=$(cat "$OCE_GW_DIR/name")
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" >/dev/null
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" --loop 120 >/dev/null &
renew=$!
trap 'kill "$renew" 2>/dev/null || true; rm -f "$INSTALLER_TOKEN_FILE"' EXIT
openshell -g "$gw" provider profile import --file "$ROOT/.fullsend/profiles/oce-test-kube.yaml"
KUBE_TOKEN=$(cat "$INSTALLER_TOKEN_FILE")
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
fullsend run oce-install --fullsend-dir "$ROOT/.fullsend" --target-repo "$target_repo" || rc=$?
rm -f "$WORK_DIR/vertex-placeholder.json"
[ "$rc" -eq 0 ] && [ -s "$OCE_INSTALL_OUTPUT" ] && jq -e '.result == "PASS" and .exit_code == 0' "$OCE_INSTALL_OUTPUT" >/dev/null || exit 1
# Runner phase after the sandbox: the credential source with the EnMaaS key and the Agent,
# made with the runner's own token. The sandbox never sees the key or the seeded Secrets.
rm -f "$INSTALLER_TOKEN_FILE"
export ENMAAS_API_KEY_FILE=$RUNNER_ENMAAS_KEY_FILE SA_FILE=$RUNNER_SA_FILE OCE_SANDBOX_MODE=no
bash "$ROOT/install-oce.sh" post-sandbox
bash "$ROOT/install-oce.sh" model-source
bash "$ROOT/install-oce.sh" agent
# Verify the deployments and their resolved controller pin from the runner.
kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" rollout status deploy/openclaw-enterprise-api --timeout=60s >/dev/null
kubectl --kubeconfig "$KUBECONFIG" -n "$OCE_PREFIX-system" rollout status deploy/openclaw-enterprise-worker --timeout=60s >/dev/null
python3 -I "$ROOT/scripts/oce_verify_deployments.py"
# Execute a separate fresh challenge from the runner-owned checkout and state.
# Keep the raw turn and verification evidence private; neither comes from the sandbox.
python3 -I "$ROOT/scripts/oce_verify_runner.py" > "$WORK_DIR/verification.json"
jq -e '.result == "pass"' "$WORK_DIR/verification.json" >/dev/null
