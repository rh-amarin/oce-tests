#!/usr/bin/env bash
# Make a throwaway OpenShell gateway on hyp0 for the fullsend run, the way HyperShell's
# hosted fullsend does it (.github/workflows/fullsend.yml there):
#
#  1. GitHub OIDC token -> the HyperShell CI token broker, acting as the
#     imported PlatformServiceAccount oce-fixer
#     (.hypershell/platform/oce-fixer-psa.yaml). hsctl logs in with it.
#  2. hsctl apply a Gateway named oce-test-<issue>-<run>-fullsend (oce-test-<issue>-<run>-external for the OCE gateway).
#  3. When the gateway has a route and an OIDC client, log the openshell CLI in
#     with a broker gateway token (audience = gateway ID, same account).
#  4. Load the Vertex key into the gateway's google-cloud provider. The key stays
#     on the gateway; the sandbox sees only a placeholder token.
#
# Usage: gateway-up.sh            (the workflow starts it in the background)
# Env:   OCE_GW_DIR               state dir; this script writes name, id,
#                                 gateway.json, then `ready` or `failed` (reason)
#        OCE_GW_MODE              fullsend (default): step 4 above
#                                 external: the gateway OCE runs its sandboxes on. Instead of step 4,
#                                 give the PlatformServiceAccount in OCE_PSA_FILE
#                                 admin on it and write OCE's credential to
#                                 OCE_SA_FILE (mode 0600)
#        OCE_GW_NAME              gateway name (default oce-test-<issue>-<run>-fullsend;
#                                 the workflow names the external one
#                                 oce-test-<issue>-<run>-external)
#        OCE_ISSUE                issue number for the default name (default 0)
#        OCE_GW_STALE_PREFIX      external mode: space-separated name prefixes; first
#                                 delete other gateways that start with one (a kept
#                                 install's gateway), except those ending -fullsend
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
MODE=${OCE_GW_MODE:-fullsend}
case "$MODE" in
  fullsend) : "${OCE_VERTEX_KEY_FILE:?}" "${ANTHROPIC_VERTEX_PROJECT_ID:?}" ;;
  external) : "${OCE_SA_FILE:?Set OCE_SA_FILE}" "${OCE_PSA_FILE:?Set OCE_PSA_FILE}" ;;
  *) echo "gateway-up: OCE_GW_MODE must be fullsend or external" >&2; exit 2 ;;
esac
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

name=${OCE_GW_NAME:-"oce-test-${OCE_ISSUE:-0}-${GITHUB_RUN_ID:-local}-fullsend"}
if [ "$MODE" = external ] && [ -n "${OCE_GW_STALE_PREFIX:-}" ]; then
  hsctl list gateways -o json | jq -r --arg p "$OCE_GW_STALE_PREFIX" --arg n "$name" \
    '($p | split(" ") | map(select(length > 0))) as $ps | (.items // [])[] |
     select(.name != $n and (.name | endswith("-fullsend") | not) and (.name as $x | $ps | any(. as $q | $x | startswith($q)))) |
     "\(.id) \(.name)"' |
  while read -r sid sname; do
    echo "gateway-up: deleting the earlier gateway $sname ($sid)"
    hsctl delete gateway "$sid" --yes >/dev/null || echo "gateway-up: could not delete $sname" >&2
  done || echo "gateway-up: could not list earlier gateways; the nightly sweep removes them" >&2
fi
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

if [ "$MODE" = external ]; then
  # The credential OCE stores. A service account may not create gateway service
  # accounts, so OCE uses a REST-created PlatformServiceAccount (OCE_PSA_FILE,
  # made once by a person). Give it admin on this gateway (an owner may grant,
  # GTW-ACC-04); its tokens then carry this gateway's roles when they ask for
  # the gateway scope hs-gw-<gateway client> (PLAT-PSA-09).
  psa_id=$(jq -er .id "$OCE_PSA_FILE") || fail "OCE_PSA_FILE has no account id"
  ok=false
  for i in 1 2 3 4 5 6; do
    if [ $((SECONDS - login_at)) -ge 120 ]; then relogin || true; fi
    if hsctl create gatewayAccess --gateway-id "$id" --service-account-id "$psa_id" --role admin \
         >/dev/null 2>"$OCE_GW_DIR/grant.err" || grep -qi "already" "$OCE_GW_DIR/grant.err"; then
      ok=true; break
    fi
    echo "gateway-up: grant attempt $i/6 failed: $(tail -n1 "$OCE_GW_DIR/grant.err" | cut -c1-200); retrying in 20s"
    sleep 20
  done
  [ "$ok" = true ] || fail "could not give the OCE account admin on $name: $(tail -n1 "$OCE_GW_DIR/grant.err" | cut -c1-200)"
  hsctl get gateway "$id" > "$OCE_GW_DIR/gateway.json" || fail "could not read gateway $name"
  rm -f "$OCE_SA_FILE"
  python3 -I - "$OCE_GW_DIR/gateway.json" "$OCE_PSA_FILE" "$OCE_SA_FILE" "$name" <<'PY' || fail "could not build the OCE credential for $name"
import json, os, sys
gw, psa = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
oidc = gw.get('oidc') or {}
if isinstance(oidc, str):
    oidc = json.loads(oidc)
ep = (gw.get('route_address') or '').strip()
for a, b in (('grpcs://', 'https://'), ('grpc://', 'http://')):
    if ep.startswith(a):
        ep = b + ep[len(a):]
c = psa.get('credential') or {}
bundle = {'name': psa.get('name'), 'gateway_id': gw['id'], 'gateway_name': sys.argv[4],
          'credential': {'grant_type': 'client_credentials', 'issuer': c.get('issuer') or oidc.get('issuer'),
                         'token_endpoint': c['token_endpoint'], 'client_id': c['client_id'],
                         'client_secret': c['client_secret'], 'audience': oidc['audience'],
                         'scope': 'hs-gw-' + oidc['client_id'], 'gateway_endpoint': ep,
                         'gateway_name': sys.argv[4]}}
fd = os.open(sys.argv[3], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as f:
    json.dump(bundle, f)
PY
  # Check the account really gets a token for this gateway (Keycloak links the scope).
  ok=false
  for i in 1 2 3 4 5 6; do
    python3 -I "$ROOT/scripts/sa_login.py" --bundle "$OCE_SA_FILE" --gateway "$name" 2>"$OCE_GW_DIR/token.err" && { ok=true; break; }
    echo "gateway-up: gateway token attempt $i/6 failed: $(tail -n1 "$OCE_GW_DIR/token.err" | cut -c1-200); retrying in 20s"
    sleep 20
  done
  [ "$ok" = true ] || fail "the OCE account gets no token for $name: $(tail -n1 "$OCE_GW_DIR/token.err" | cut -c1-200)"
  printf '%s\n' "$SECONDS" > "$OCE_GW_DIR/ready"
  echo "gateway-up: $name ready (OCE account has admin)"
  exit 0
fi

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
