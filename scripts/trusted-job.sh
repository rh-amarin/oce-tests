#!/usr/bin/env bash
# Runs only in the trusted OpenShell sandbox. No inference and no GitHub credentials.
set -euo pipefail
umask 077
cd /sandbox/trusted
export HOME=/sandbox/trusted/home WORK_DIR=/sandbox/trusted/work
# Use the uploaded test-gateway identity even when the host image supplies
# defaults for a different CLI configuration.
export XDG_CONFIG_HOME=$HOME/.config OPENSHELL_NO_BROWSER=1
unset OPENSHELL_GATEWAY OPENSHELL_GATEWAY_ENDPOINT OPENSHELL_WORKSPACE
export OCE_GW_DIR=$HOME OCE_TEST_GW_DIR=/sandbox/trusted/test-gateway
export SA_FILE=$PWD/sa.json ENMAAS_API_KEY_FILE=$PWD/enmaas KUBECONFIG=$PWD/kubeconfig
export OCE_NATIVE=true OCE_TRUSTED_JOB=yes OCE_SANDBOX_MODE=yes OCE_SAFE_CLEANUP=yes OCE_KEEP=no
export OCE_REDACT_FILES="$SA_FILE:$ENMAAS_API_KEY_FILE:$PWD/oce-test-token:$WORK_DIR/installer-token"
export OCE_REDACT_VARS=KEYCLOAK_ADMIN_CLIENT_SECRET
export PATH="$PWD/bin:$PATH"
mkdir -p "$HOME" "$WORK_DIR" "$OCE_TEST_GW_DIR" bin
exec >job.log 2>&1
phase() { echo "$1" > "$WORK_DIR/trusted-phase"; }
phase inputs
while IFS= read -r -d '' pair; do export "$pair"; done < environment
[ "$OCE_TEST_PREFIX" = "fs$GITHUB_RUN_ID" ]
jq -er .gateway_name "$SA_FILE" > "$OCE_TEST_GW_DIR/name"
touch "$OCE_TEST_GW_DIR/ready"
export OCE_GATEWAY_IP=$(cat gateway-ip)
phase tools
gzip -dc openshell.gz > bin/openshell
chmod 700 bin/openshell
openshell --version
for tool in jq helm skopeo yq git go node openssl kubectl setsid timeout python3 curl; do
  command -v "$tool" || { phase "missing-$tool"; exit 1; }
done
phase checkout
git init -q repo
cd repo
git fetch -q ../source.bundle HEAD
git checkout -q --detach FETCH_HEAD
[ "$(git rev-parse HEAD)" = "$1" ]
phase test-gateway
python3 -I scripts/sa_login.py --bundle "$SA_FILE" --gateway "$(cat "$OCE_TEST_GW_DIR/name")"
# "status" alone does not prove that the sandbox service is reachable.
for i in 1 2 3; do
  if timeout -k 5 35 openshell -g "$(cat "$OCE_TEST_GW_DIR/name")" --workspace default sandbox list -o json \
      > "$HOME/list.json" 2> "$HOME/list.err" &&
      jq -e '(.sandboxes|type)=="array"' "$HOME/list.json" >/dev/null; then break; fi
  if [ "$i" = 3 ]; then
    if grep -Eiq 'permission|denied|unauth|forbidden|403|401' "$HOME/list.err"; then phase gateway-permission
    elif grep -Eiq 'TLS|certificate|issuer' "$HOME/list.err"; then phase gateway-tls
    elif grep -Eiq 'transport|connect|proxy|dns|tcp|unavailable' "$HOME/list.err"; then phase gateway-network
    elif grep -Eiq 'file|directory|config|not found' "$HOME/list.err"; then phase gateway-config
    elif grep -Eiq 'argument|unexpected|invalid' "$HOME/list.err"; then phase gateway-cli
    elif [ ! -s "$HOME/list.err" ]; then phase gateway-response; fi
    exit 1
  fi
  sleep 10
done
phase cluster
kubectl --request-timeout=30s get network.config.openshift.io cluster -o name
phase running
echo "$GITHUB_RUN_ID" > "$WORK_DIR/trusted-execution"
bash scripts/run-compatibility.sh
phase complete
