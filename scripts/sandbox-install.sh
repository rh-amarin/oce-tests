#!/usr/bin/env bash
# Runs only in the Fullsend sandbox. The gateway supplies a token placeholder.
set -euo pipefail
umask 077
set +x
: "${KUBE_TOKEN:?}" "${OCE_TEST_API_URL:?}" "${OCE_PREFIX:?}" "${OCE_GATEWAY_IP:?}" "${FULLSEND_OUTPUT_DIR:?}"
case "$KUBE_TOKEN" in openshell:resolve:env:*) ;; *) echo 'refusing non-placeholder Kubernetes credential' >&2; exit 1;; esac
case "$OCE_TEST_API_URL" in https://c111-e.us-east.containers.cloud.ibm.com:31195) ;; *) echo 'unexpected Kubernetes API endpoint' >&2; exit 1;; esac
case "$OCE_PREFIX" in fs[0-9]*) ;; *) echo 'invalid test prefix' >&2; exit 1;; esac
case "$OCE_PREFIX" in *[!a-z0-9]*) echo 'invalid test prefix' >&2; exit 1;; esac
export OCE_SANDBOX_MODE=yes KUBECONFIG=/tmp/oce-kubeconfig SA_FILE=/tmp/oce-input/gateway.json RUN_DIR=/tmp/oce-state
mkdir -p "$RUN_DIR/keycloak" "$FULLSEND_OUTPUT_DIR"
cp /tmp/oce-input/oidc.json "$RUN_DIR/keycloak/oidc.json"
cat > "$KUBECONFIG" <<YAML
apiVersion: v1
kind: Config
clusters:
- name: oce-test
  cluster:
    server: $OCE_TEST_API_URL
users:
- name: fs-installer
  user:
    token: $KUBE_TOKEN
contexts:
- name: oce-test
  context:
    cluster: oce-test
    user: fs-installer
current-context: oce-test
YAML
started=$(date +%s)
rc=0
bash ./install-oce.sh run > "$RUN_DIR/install.log" 2>&1 || rc=$?
step=$(awk -F '\t' '$2=="FAIL" {s=$1} END {print s}' "$RUN_DIR/run/steps.tsv" 2>/dev/null || true)
result=FAIL
[ "$rc" -ne 0 ] || result=PASS
jq -n --arg result "$result" --argjson rc "$rc" --arg step "$step" --argjson sec "$(($(date +%s)-started))" '{result:$result,exit_code:$rc,failed_step:$step,seconds:$sec}' > "$FULLSEND_OUTPUT_DIR/agent-result.json"
printf 'OCE installation: %s%s\n' "$result" "${step:+ (failed step: $step)}"
[ "$rc" -eq 0 ]
