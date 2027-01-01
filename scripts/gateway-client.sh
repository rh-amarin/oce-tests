#!/usr/bin/env bash
# OpenShift Job invoked by D. No cluster login, GitHub token or upstream model key.
set -euo pipefail
umask 077
exec >/tmp/client.log 2>&1
export HOME=/tmp/client PATH="/tools:$PATH" WORK_DIR=/tmp/work OCE_TEST_GW_DIR=/task OCE_CLI_JOB=yes
while IFS= read -r -d '' pair; do export "$pair"; done < /task/environment
gw=$(cat /task/name)
mkdir -p "$WORK_DIR" "$HOME/.config/openshell/gateways"
ln -s /login "$HOME/.config/openshell/gateways/$gw"
git init -q /tmp/repo
cd /tmp/repo
git unpack-objects < /task/objects
printf "%s\n" "$(cat /task/base)" > .git/shallow
git checkout -q --detach "$(cat /task/base)"
rc=0
if [ "$1" = install ]; then
  # Projected Secret entries are symlinks. Materialize only B's public inputs
  # in a private directory and retain sandbox-execute's symlink rejection.
  export OCE_INSTALL_INPUT=$WORK_DIR/input OCE_INSTALL_OUTPUT=$WORK_DIR/agent-result.json
  mkdir -m 700 "$OCE_INSTALL_INPUT"
  for input in gateway.json oidc.json callback-ca.pem; do
    cat "/task/$input" > "$OCE_INSTALL_INPUT/$input"
  done
  if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
    for input in custom-images.json custom-controller.inspect.json custom-runtime.inspect.json; do
      cat "/task/$input" > "$OCE_INSTALL_INPUT/$input"
    done
  fi
  export OCE_PREFIX=$OCE_TEST_PREFIX OCE_EXEC_GATEWAY=$gw OCE_EXEC_NAME="oce-a-$GITHUB_RUN_ID-$OCE_ATTEMPT"
  clean=true
  echo gateway-login-profile > "$WORK_DIR/install-phase"
  if openshell -g "$gw" provider profile import --file .fullsend/profiles/oce-test-kube.yaml; then
    echo gateway-login-provider > "$WORK_DIR/install-phase"
    export KUBE_TOKEN=$(cat /task/installer)
    if openshell -g "$gw" provider create --name oce-test-kube --type oce-test-kube --credential KUBE_TOKEN; then
      unset KUBE_TOKEN
      echo sandbox > "$WORK_DIR/install-phase"
      bash scripts/sandbox-execute.sh || rc=$?
      openshell -g "$gw" provider delete oce-test-kube || clean=false
    else rc=1; fi
    openshell -g "$gw" provider profile delete oce-test-kube || clean=false
  else rc=1; fi
  [ -s "$OCE_INSTALL_OUTPUT" ] || echo null > "$OCE_INSTALL_OUTPUT"
  jq -nc --arg phase "$(cat "$WORK_DIR/install-phase")" --argjson rc "$rc" --argjson clean "$clean" \
    --slurpfile result "$OCE_INSTALL_OUTPUT" '{ok:($rc==0 and $clean),phase:$phase,installer:$result[0],clean:$clean}' > /dev/termination-log
else
  mkdir -p "$WORK_DIR/input/repo"
  git show "$OCE_CANDIDATE_SHA:install-oce.sh" > "$WORK_DIR/input/repo/install-oce.sh"
  cp /task/diagnosis "$WORK_DIR/input/log.txt"
  cp /task/relay.token "$WORK_DIR/"
  export OCE_DECISION_FILE=$WORK_DIR/decision
  bash scripts/native-agent.sh fix "$WORK_DIR" || rc=$?
  [ "$rc" = 0 ] || echo null > "$OCE_DECISION_FILE"
  jq -nc --arg phase "$(cat "$WORK_DIR/native-phase")" --argjson rc "$rc" --slurpfile result "$OCE_DECISION_FILE" \
    '{ok:($rc==0),phase:$phase,decision:$result[0]}' > /dev/termination-log
fi
