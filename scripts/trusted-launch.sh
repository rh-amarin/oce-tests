#!/usr/bin/env bash
# Actions owns the two gateways and GitHub authorization. Only trusted-job.sh
# runs the native compatibility loop. No local fallback on transport failure.
set -euo pipefail
umask 077
# Only the token minting subprocess needs signing credentials.
export -n OCE_AGENT_APP_KEY OCE_AGENT_APP_ID
dir=$OCE_GW_DIR
name="trusted-$GITHUB_RUN_ID"
gw="oce-test-$ISSUE-$GITHUB_RUN_ID-trusted"
mkdir -p "$dir"
phase() { echo "$1" > "$WORK_DIR/launch-phase"; echo "Trusted OpenShell launch - $1"; }
phase gateway
export HYPERSHELL_CONFIG=$dir/hsctl-config.yaml
OCE_GW_MODE=trusted OCE_GW_NAME=$gw bash scripts/hosted/gateway-up.sh > "$dir/up.log" 2>&1
[ "$(cat "$dir/id")" != "$(cat "$OCE_TEST_GW_DIR/id")" ]
[ "$(cat "$dir/id")" != "$OCE_SHARED_GATEWAY_ID" ]
python3 -I scripts/hosted/gateway_login.py --gateway "$gw" --gateway-file "$dir/gateway.json" --loop 100 > "$dir/login.log" 2>&1 &
renew=$!
trap 'kill "$renew" 2>/dev/null || true' EXIT
box() { openshell -g "$gw" --workspace default sandbox "$@"; }
remote() { box exec --no-login-shell --no-tty --workdir /sandbox --timeout "$1" "$name" -- "${@:2}"; }
phase stage
[ -z "${OCE_TEST_CA:-}" ]
p=$dir/trusted
mkdir "$p"
cp "$SA_FILE" "$p/sa.json"
cp "$ENMAAS_API_KEY_FILE" "$p/enmaas"
cp "$SECRETS_DIR/oce-test-token" "$p/"
sed 's|^    tokenFile: .*|    tokenFile: /sandbox/trusted/oce-test-token|' "$KUBECONFIG" > "$p/kubeconfig"
host=$(jq -er '.credential.gateway_endpoint | sub("^https://"; "") | split(":")[0]' "$SA_FILE")
getent ahostsv4 "x--y.$host" | awk 'NR==1 {print $1}' > "$p/gateway-ip"
[ -s "$p/gateway-ip" ]
# Public DNS for the repair pod egress policy. A proxy-only sandbox may
# resolve destinations through CONNECT without local DNS answers.
getent ahostsv4 api.enmaas.devshift.net | awk '{print $1}' | sort -u > "$p/model-ips" || true
cp scripts/trusted-job.sh scripts/trusted_control.py "$p/"
git bundle create "$p/source.bundle" HEAD
gzip -c "$(command -v gh)" > "$p/gh.gz"
python3 -I scripts/trusted_control.py stage "$p" > "$dir/policy.yaml"
(cd "$p" && sha256sum -- * > checksums)
phase create
for i in 1 2 3 4; do
  if box list --page-size 100 -o json 2>"$dir/list.log" |
    jq -e '(.sandboxes | type == "array") and (.sandboxes | length == 0) and ((.next_page_token // "") == "")' >/dev/null; then break; fi
  [ "$i" != 4 ] || exit 1
  sleep 10
done
box create --name "$name" --from "$(cat policies/installer-image)" --policy "$dir/policy.yaml" \
  --no-auto-providers --no-tty --detach -- /bin/bash -c "$(cat scripts/trusted-entrypoint.sh)" \
  trusted "$(git rev-parse HEAD)" "$(sha256sum "$p/checksums" | cut -d ' ' -f1)" > "$dir/create.log" 2>&1 || {
    if grep -Eiq 'policy|yaml|glob' "$dir/create.log"; then phase policy; fi
    exit 1
  }
phase upload
box upload --no-git-ignore "$name" "$p" /sandbox > "$dir/upload.log" 2>&1
rm -rf "$p"
phase monitor
snapshot() {
  (ulimit -f 2048; remote 45 env WORK_DIR=/sandbox/trusted/work python3 -I /sandbox/trusted/trusted_control.py snapshot "$1") \
    > "$dir/response" 2>"$dir/snapshot.log" &&
    python3 -I scripts/trusted_control.py receive "$1" < "$dir/response" 2>>"$dir/snapshot.log"
}
# Only the CI owner provisions the installer credential. The remote job
# selects neither the account nor the gateway, token lifetime or profile.
provider() {
  local test_gw
  test_gw=$(cat "$OCE_TEST_GW_DIR/name") || return 1
  python3 -I scripts/hosted/gateway_login.py --gateway "$test_gw" --gateway-file "$OCE_TEST_GW_DIR/gateway.json" || return 1
  if [ "$1" = revoke ]; then
    openshell -g "$test_gw" provider delete oce-test-kube &&
      openshell -g "$test_gw" provider profile delete oce-test-kube
  else
    openshell -g "$test_gw" provider profile import --file .fullsend/profiles/oce-test-kube.yaml || return 1
    local KUBE_TOKEN
    KUBE_TOKEN=$(kubectl -n "$OCE_TEST_PREFIX-system" create token "$OCE_TEST_PREFIX-installer" --duration=2h) || return 1
    export KUBE_TOKEN
    openshell -g "$test_gw" provider create --name oce-test-kube --type oce-test-kube --credential KUBE_TOKEN
  fi
}
transfer() (
  set -e
  reply="$dir/$nonce"
  mkdir "$reply" || exit 1
  if [ "$op" = refresh ]; then
    OCE_AGENT_APP_KEY="$OCE_AGENT_APP_KEY" OCE_AGENT_APP_ID="$OCE_AGENT_APP_ID" OCE_APP_GATE_READ=yes \
      bash scripts/app-token.sh "$reply/gate-token" || exit 1
  else
    (ulimit -f 2048; remote 45 cat "/sandbox/trusted/work/$nonce.json") > "$dir/task" || exit 1
    python3 -I scripts/trusted_control.py dispatch "$op" "$reply" < "$dir/task" || exit 1
    rm -f "$dir/task"
  fi
  box upload --no-git-ignore "$name" "$reply" /sandbox/trusted/work || exit 1
  rm -rf "$reply"
)
answered=
failures=0
started=$SECONDS
while (( SECONDS - started < 10950 )); do
  sleep 15
  if ! snapshot live; then
    failures=$((failures+1))
    [ "$failures" -lt 8 ] || exit 1
    continue
  fi
  failures=0
  [ ! -s "$WORK_DIR/trusted-exit" ] || break
  if [ ! -s "$WORK_DIR/trusted-phase" ] && (( SECONDS - started > 240 )); then phase startup; exit 1; fi
  nonce=$(cat "$WORK_DIR/request" 2>/dev/null || true)
  if [[ "$nonce" =~ ^(install|repair|refresh|provision|revoke)-[0-9a-f]{32}$ && "$nonce" != "$answered" ]]; then
    answer=deny
    op=${nonce%%-*}
    case "$op" in
      provision|revoke)
        if provider "$op" > "$dir/provider.log" 2>&1; then answer=ok; fi ;;
      install|repair|refresh)
        if transfer > "$dir/transport.log" 2>&1; then answer=ok; fi ;;
    esac
    answered=$nonce
    for _ in 1 2 3; do
      if remote 30 touch "/sandbox/trusted/work/$answer-$nonce" > "$dir/answer.log" 2>&1; then break; fi
    done
  fi
done
rc=$(cat "$WORK_DIR/trusted-exit")
phase evidence
snapshot live || true
snapshot final || { sleep 5; snapshot final; }
[ "$rc" = 0 ] && [ "$(cat "$WORK_DIR/trusted-phase")" = complete ] || exit 1
touch "$WORK_DIR/trusted-verified"
phase complete
