#!/usr/bin/env bash
# One short-lived repair sandbox on the per-run gateway, with no providers.
set -euo pipefail
umask 077
[ "$#" = 2 ] && [ "$1" = fix ] && [ -s "$2/input/log.txt" ] && [ -s "$2/input/repo/install-oce.sh" ] || exit 2
root=$(cd "$(dirname "$0")/.." && pwd)
if [ "${OCE_TRUSTED_JOB:-}" = yes ]; then
  python3 -I "$root/scripts/gateway_job.py" repair
  python3 -I "$root/scripts/result_metadata.py" turn "$WORK_DIR/decision" >> "$WORK_DIR/usage.jsonl"
  python3 -I "$root/scripts/native_agent.py" patch "$2" < "$WORK_DIR/decision"
  exit
fi
gw=$(cat "$OCE_TEST_GW_DIR/name")
# OpenShell limits routable sandbox names to 19 characters.
name="nf-$GITHUB_RUN_ID-$OCE_ATTEMPT"
[ "${#name}" -le 19 ] || exit 1
dir="$WORK_DIR/$name"
mkdir -p "$dir/task"
cp "$root/scripts/native_agent.py" "$dir/task/"
cp "$WORK_DIR/relay.token" "$dir/task/token"
host=${OCE_INFERENCE_PROXY_HOST:?}
[[ "$host" =~ ^oce-relay-[a-f0-9]{16}\.[a-z0-9.-]+$ ]] || exit 1
echo "$host" > "$dir/task/host"
cp "$2/input/repo/install-oce.sh" "$dir/task/source"
cp "$2/input/log.txt" "$dir/task/failure"
cat > "$dir/policy.yaml" <<EOF
version: 1
filesystem_policy:
  include_workdir: true
  read_only: [/bin, /usr, /lib, /proc, /dev/urandom, /app, /etc]
  read_write: [/sandbox, /tmp, /dev/null]
landlock:
  compatibility: best_effort
network_policies:
  inference:
    endpoints:
      - host: $host
        port: 443
        protocol: rest
        enforcement: enforce
        rules:
          - allow: {method: POST, path: "/v1/responses"}
    binaries:
      - {path: "**/python3*"}
EOF
login() {
  [ "${OCE_CLI_JOB:-}" != yes ] || return 0
  python3 -I "$root/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_TEST_GW_DIR/gateway.json" >/dev/null
}
sandbox() { openshell -g "$gw" --workspace default sandbox "$@"; }
phase() { echo "$1" > "$WORK_DIR/native-phase"; }
phase login
login
cleanup() {
  rc=$?
  login && sandbox delete "$name" >/dev/null || { if [ "$rc" = 0 ]; then phase deletion; fi; rc=1; }
  rm -f "$dir/task/token"
  exit "$rc"
}
trap cleanup EXIT
phase create
if ! sandbox create --name "$name" --from "$(cat "$root/policies/installer-image")" \
  --policy "$dir/policy.yaml" --no-auto-providers --no-tty --detach -- /bin/sleep 600 > "$dir/create.log" 2>&1; then
  if grep -Eiq 'length|too long' "$dir/create.log"; then phase name-limit
  elif grep -Eiq 'policy|yaml|glob' "$dir/create.log"; then phase policy
  elif grep -Eiq 'forbidden|permission|unauthenticated' "$dir/create.log"; then phase authorization
  elif grep -Eiq 'image|pull' "$dir/create.log"; then phase image
  elif grep -Eiq 'provider' "$dir/create.log"; then phase provider
  fi
  exit 1
fi
login
phase upload
sandbox upload --no-git-ignore "$name" "$dir/task" /sandbox >/dev/null
phase inference
(ulimit -f 128; sandbox exec --no-login-shell --no-tty --workdir /sandbox/task --timeout 180 "$name" -- \
  python3 -I native_agent.py > "$dir/decision")
phase decision
if [ -n "${OCE_DECISION_FILE:-}" ]; then
  cp "$dir/decision" "$OCE_DECISION_FILE"
  exit
fi
python3 -I "$root/scripts/native_agent.py" patch "$2" < "$dir/decision"
