#!/usr/bin/env bash
# Actions owns the two gateways and GitHub authorization. Only trusted-job.sh
# runs the native compatibility loop. No local fallback on transport failure.
set -euo pipefail
umask 077
dir=$OCE_GW_DIR
name="trusted-$GITHUB_RUN_ID"
gw="oce-test-$ISSUE-$GITHUB_RUN_ID-trusted"
mkdir -p "$dir"
phase() { echo "$1" > "$WORK_DIR/launch-phase"; echo "Trusted OpenShell launch - $1"; }
# One-time recovery for the failed clean run in #100. Never select by prefix.
if [ "$ISSUE" = 100 ]; then
  phase recovery
  (
    export OCE_GW_DIR="$dir/previous" HYPERSHELL_CONFIG="$dir/previous.yaml"
    mkdir "$OCE_GW_DIR"
    BROKER_AUDIENCE=hypershell-api bash scripts/hosted/ci-broker-exchange.sh "$dir/previous-token"
    hsctl login --url "$HYPERSHELL_API_URL" --token-file "$dir/previous-token"
    rm -f "$dir/previous-token"
    previous=oce-test-100-52959203733-external
    printf '%s\n' "$previous" > "$OCE_GW_DIR/name"
    hsctl list gateways -o json | jq -er --arg n "$previous" 'select((.metadata.continue // "")=="") |
      [.items[] | select(.name==$n)] | if length==0 then "absent" elif length==1 then .[0].id else error("duplicate") end' > "$OCE_GW_DIR/id"
    [ "$(cat "$OCE_GW_DIR/id")" != absent ] || exit 0
    [ "$(sha256sum "$OCE_GW_DIR/id" | cut -d ' ' -f1)" = "351630f817c0184320201d46df24a86d5dc69f2495546099dfadae2873b75b2e" ]
    [ -z "$(kubectl get namespace fs52959203733-system fs52959203733-db fs52959203733-bridge --ignore-not-found -o name || echo uncertain)" ]
    [ -z "$(kubectl get namespace -l oce-test-install=fs52959203733 -o name || echo uncertain)" ]
    bash scripts/hosted/gateway-down.sh
    test -e "$OCE_GW_DIR/deleted"
  ) > "$dir/recovery.log" 2>&1
  echo "Previous test gateway absence verified"
fi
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
cp scripts/trusted-job.sh scripts/trusted_control.py "$p/"
git bundle create "$p/source.bundle" HEAD
gzip -c "$(command -v openshell)" > "$p/openshell.gz"
python3 -I scripts/trusted_control.py stage "$p" > "$dir/policy.yaml"
phase create
box create --name "$name" --from "$(cat policies/installer-image)" --policy "$dir/policy.yaml" \
  --no-auto-providers --no-tty --detach -- /bin/sleep 11400 > "$dir/create.log" 2>&1 || {
    if grep -Eiq 'policy|yaml|glob' "$dir/create.log"; then phase policy; fi
    exit 1
  }
phase upload
box upload --no-git-ignore "$name" "$p" /sandbox > "$dir/upload.log" 2>&1
rm -rf "$p"
phase execute
remote 10800 bash /sandbox/trusted/trusted-job.sh "$(git rev-parse HEAD)" > "$dir/exec.log" 2>&1 &
pid=$!
snapshot() {
  (ulimit -f 2048; remote 45 env WORK_DIR=/sandbox/trusted/work python3 -I /sandbox/trusted/trusted_control.py snapshot "$1") \
    > "$dir/response" 2>"$dir/snapshot.log" &&
    python3 -I scripts/trusted_control.py receive "$1" < "$dir/response" 2>>"$dir/snapshot.log"
}
answered=
while kill -0 "$pid" 2>/dev/null; do
  sleep 15
  snapshot live || continue
  nonce=$(cat "$WORK_DIR/request" 2>/dev/null || true)
  if [[ "$nonce" =~ ^[0-9a-f]{32}$ && "$nonce" != "$answered" ]]; then
    answer=deny
    if python3 -I scripts/gate.py --repo "$REPOSITORY" --issue "$ISSUE" >/dev/null; then answer=ok; fi
    if remote 30 touch "/sandbox/trusted/work/$answer-$nonce" > "$dir/answer.log" 2>&1; then answered=$nonce; fi
  fi
done
rc=0
wait "$pid" || rc=$?
phase evidence
snapshot live || true
snapshot final || { sleep 5; snapshot final; }
[ "$rc" = 0 ] && [ "$(cat "$WORK_DIR/trusted-phase")" = complete ] || exit 1
touch "$WORK_DIR/trusted-verified"
phase complete
