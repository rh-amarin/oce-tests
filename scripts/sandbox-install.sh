#!/usr/bin/env bash
# Runs only in the Fullsend sandbox. The gateway supplies a token placeholder.
set -euo pipefail
umask 077
set +x
for required in KUBE_TOKEN OCE_TEST_API_URL OCE_PREFIX OCE_GATEWAY_IP FULLSEND_OUTPUT_DIR; do
  if [ -z "${!required:-}" ]; then printf 'OCE_SANDBOX: missing-%s\n' "$required"; exit 1; fi
done
case "$KUBE_TOKEN" in openshell:resolve:env:*) ;; *) echo 'refusing non-placeholder Kubernetes credential' >&2; exit 1;; esac
case "$OCE_TEST_API_URL" in https://c111-e.us-east.containers.cloud.ibm.com:31195) ;; *) echo 'unexpected Kubernetes API endpoint' >&2; exit 1;; esac
case "$OCE_PREFIX" in fs[0-9]*) ;; *) echo 'invalid test prefix' >&2; exit 1;; esac
case "$OCE_PREFIX" in *[!a-z0-9]*) echo 'invalid test prefix' >&2; exit 1;; esac
export OCE_CALLBACK_CA_FILE=/tmp/oce-input/callback-ca.pem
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
if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
  for f in custom-images.json custom-controller.inspect.json custom-runtime.inspect.json; do
    [ -f "/tmp/oce-input/$f" ] && [ ! -L "/tmp/oce-input/$f" ]
  done
  mkdir -p /tmp/oce-custom-bin
  cp scripts/custom-skopeo.sh /tmp/oce-custom-bin/skopeo
  chmod 700 /tmp/oce-custom-bin/skopeo
  export OCE_CUSTOM_INSPECT_DIR=/tmp/oce-input PATH="/tmp/oce-custom-bin:$PATH"
fi
printf 'OCE_SANDBOX: ready\n'
started=$(date +%s)
rc=0
bash ./install-oce.sh run > "$RUN_DIR/install.log" 2>&1 || rc=$?
step=$(awk -F '\t' '$2=="FAIL" {s=$1} END {print s}' "$RUN_DIR/run/steps.tsv" 2>/dev/null || true)
case "$step" in
  ''|images|postgres|keycloak|callback-prepare|render|install|worker|tenant|model|callback|console|bridge|harness|agent|agent-routes|oidc|oidc-users) ;;
  *) step=unknown ;;
esac
result=FAIL
[ "$rc" -ne 0 ] || result=PASS
diag=null
if [ "$result" = FAIL ] && [ "$step" = agent ]; then
  # Only allowlisted fields leave the sandbox; raw provider output stays private.
  diag=$(python3 -I scripts/agent-diagnostics.py from-run "$RUN_DIR" 2>/dev/null) || diag=null
fi
jq -n --arg result "$result" --argjson rc "$rc" --arg step "$step" --argjson sec "$(($(date +%s)-started))" --argjson diag "$diag" \
  '{result:$result,exit_code:$rc,failed_step:$step,seconds:$sec} + (if $diag == null then {} else {agent_diagnostics:$diag} end)' > "$FULLSEND_OUTPUT_DIR/agent-result.json"
# Share only a fixed failure category; raw installation logs remain private.
if [ "$result" = FAIL ] && [ -n "$step" ] && [ "$step" != unknown ] && [ -f "$RUN_DIR/run/$step.log" ]; then
  log="$RUN_DIR/run/$step.log"
  if grep -Eiq 'forbidden|permission denied|unauthorized' "$log"; then category=permission
  elif grep -Eiq 'no such file|not found|cannot stat' "$log"; then category=missing-resource
  elif grep -Eiq 'jq: (error|compile error)|invalid json|parse error' "$log"; then category=template
  elif grep -Eiq 'timed? out|deadline exceeded|timeout' "$log"; then category=timeout
  elif grep -Eiq 'connection refused|connection reset|no such host|network is unreachable' "$log"; then category=network
  else category=unknown; fi
  printf 'OCE_DIAGNOSTIC: %s\n' "$category"
  if [ "$step" = install ]; then
    detail=$(python3 -I scripts/install-diagnostics.py "$RUN_DIR/install-detail-phase" "$log")
    printf 'OCE_INSTALL_DETAIL: %s\n' "$detail"
  fi
fi
printf 'OCE installation: %s%s\n' "$result" "${step:+ (failed step: $step)}"
[ "$rc" -eq 0 ]
