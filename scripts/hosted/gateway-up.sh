#!/usr/bin/env bash
# Make a throwaway OpenShell gateway on hyp0 for the fixer, the way HyperShell's
# hosted fullsend does it (.github/workflows/fullsend.yml there):
#
#  1. GitHub OIDC token -> the HyperShell CI token broker, acting as the
#     imported PlatformServiceAccount oce-fixer
#     (.hypershell/platform/oce-fixer-psa.yaml). hsctl logs in with it.
#  2. hsctl apply a Gateway named oce-fix-<run>-<attempt>.
#  3. When the gateway has a route and an OIDC client, log the openshell CLI in
#     with a broker gateway token (audience = gateway ID, same account).
#  4. Load the Vertex key into the gateway's google-cloud provider. The key stays
#     on the gateway; the sandbox sees only a placeholder token.
#
# Usage: gateway-up.sh            (the workflow starts it in the background)
# Env:   OCE_GW_DIR               state dir; this script writes name, id,
#                                 gateway.json, then `ready` or `failed` (reason)
#        HYPERSHELL_API_URL, CI_PROVIDER, FLEET_AUD, BROKER_SERVICE_ACCOUNT
#        OCE_VERTEX_KEY_FILE, ANTHROPIC_VERTEX_PROJECT_ID, CLOUD_ML_REGION
#        GATEWAY_PLACEMENT (default network/public,provider/ibm)
#        GATEWAY_EXCLUDED_PLACEMENT (default runtime/kata; "none" for none)
# Broker tokens live at most 180 s; this script renews them as it goes.
# Nothing secret is printed. gateway-down.sh deletes the gateway.
set -euo pipefail
umask 077
set +x
H=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$H/../.." && pwd)
: "${OCE_GW_DIR:?Set OCE_GW_DIR}"
: "${HYPERSHELL_API_URL:?}" "${CI_PROVIDER:?}" "${FLEET_AUD:?}" "${BROKER_SERVICE_ACCOUNT:?}"
: "${OCE_VERTEX_KEY_FILE:?}" "${ANTHROPIC_VERTEX_PROJECT_ID:?}"
mkdir -p "$OCE_GW_DIR"
rm -f "$OCE_GW_DIR/ready" "$OCE_GW_DIR/failed"
fail() { echo "gateway-up: $*" >&2; printf '%s\n' "$*" > "$OCE_GW_DIR/failed"; exit 1; }
# shellcheck disable=SC2154
trap 'rc=$?; [ "$rc" = 0 ] || [ -e "$OCE_GW_DIR/failed" ] || printf "exit %s\n" "$rc" > "$OCE_GW_DIR/failed"' EXIT

login_at=0
relogin() {
  local f="$OCE_GW_DIR/hs-access" rc=0
  BROKER_AUDIENCE=hypershell-api bash "$H/ci-broker-exchange.sh" "$f" || rc=$?
  [ "$rc" = 0 ] || return "$rc"
  hsctl login --token-file "$f" --url "$HYPERSHELL_API_URL" >/dev/null || { rm -f "$f"; return 1; }
  rm -f "$f"
  login_at=$SECONDS
}
rc=0; relogin || rc=$?
[ "$rc" != 3 ] || fail "the CI token broker refused (403): PlatformServiceAccount $BROKER_SERVICE_ACCOUNT is disabled or does not trust this run"
[ "$rc" = 0 ] || fail "CI token broker login failed (exit $rc)"

name="oce-fix-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
sel=$(printf '%s' "${GATEWAY_PLACEMENT:-network/public,provider/ibm}" | jq -R 'split(",")')
excl='[]'
ex=${GATEWAY_EXCLUDED_PLACEMENT:-runtime/kata}
[ "$ex" = none ] || excl=$(printf '%s' "$ex" | jq -R 'split(",") | map(select(length > 0))')
printf '%s\n' "$name" > "$OCE_GW_DIR/name"
jq -nc --arg n "$name" --argjson sel "$sel" --argjson excl "$excl" \
  '{apiVersion:"hypershell.redhat.io/v1", kind:"Gateway", metadata:{name:$n},
    spec:{placement:({selector:$sel} + (if ($excl|length) > 0 then {excludedSelector:$excl} else {} end))}}' \
  | hsctl apply -f - -o json >/dev/null || fail "hsctl apply Gateway $name failed"
id=$(hsctl list gateways -o json | jq -r --arg n "$name" '(.items//.)[] | select(.name==$n) | .id' | head -1)
[ -n "$id" ] || fail "could not resolve the id of gateway $name"
printf '%s\n' "$id" > "$OCE_GW_DIR/id"
echo "gateway-up: created $name ($id)"

# Wait for the route and OIDC client, then log the CLI in with a gateway token.
ok=false
for i in $(seq 1 40); do
  if [ $((SECONDS - login_at)) -ge 120 ]; then
    rc=0; relogin || rc=$?
    [ "$rc" != 3 ] || fail "the CI token broker refused the management token (403)"
  fi
  rc=0
  if hsctl get gateway "$id" > "$OCE_GW_DIR/gateway.json" 2>"$OCE_GW_DIR/gw.err"; then
    python3 -I "$H/gateway_login.py" --gateway "$name" --gateway-file "$OCE_GW_DIR/gateway.json" 2>>"$OCE_GW_DIR/gw.err" || rc=$?
    if [ "$rc" = 0 ]; then ok=true; echo "gateway-up: gateway token issued at t=$((i * 15))s"; break; fi
    [ "$rc" != 3 ] || fail "the CI token broker refused the gateway token (403)"
  else
    rc=1
  fi
  echo "gateway-up: waiting for $id ($i/40): $(tail -n1 "$OCE_GW_DIR/gw.err" 2>/dev/null)"
  sleep 15
done
[ "$ok" = true ] || fail "gateway $id did not become ready for a gateway token"

for i in $(seq 1 24); do
  python3 -I "$H/gateway_login.py" --gateway "$name" --gateway-file "$OCE_GW_DIR/gateway.json" >/dev/null 2>&1 || true
  openshell -g "$name" status >/dev/null 2>&1 && { echo "gateway-up: gateway answering at t=$((i * 15))s"; break; }
  sleep 15
done

# A new gateway can answer `status` before its route serves every call (seen:
# the first provider call failed with an "upstream" error). Retry the provider
# setup; each attempt renews the gateway token, which lives at most 180 s.
ok=false
for i in 1 2 3 4 5 6; do
  python3 -I "$H/gateway_login.py" --gateway "$name" --gateway-file "$OCE_GW_DIR/gateway.json" >/dev/null 2>&1 || true
  if python3 -I "$H/vertex_provider.py" ensure --fullsend-dir "$ROOT/.fullsend" \
       --credentials-file "$OCE_VERTEX_KEY_FILE" --project "$ANTHROPIC_VERTEX_PROJECT_ID" \
       --region "${CLOUD_ML_REGION:-}" --gateway "$name"; then
    ok=true; break
  fi
  echo "gateway-up: Vertex provider attempt $i/6 failed; retrying in 20s"
  sleep 20
done
[ "$ok" = true ] || fail "Vertex provider on $name failed after 6 attempts"
printf '%s\n' "$SECONDS" > "$OCE_GW_DIR/ready"  # seconds the setup took
echo "gateway-up: $name ready"
