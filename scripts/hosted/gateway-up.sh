#!/usr/bin/env bash
# Make a throwaway OpenShell gateway on hyp0 for the fixer, the way HyperShell's
# hosted fullsend does it (.github/workflows/fullsend.yml there):
#
#  1. GitHub OIDC -> keyless exchange at the hyp0 Keycloak. hyp0 maps this
#     workflow to the imported PlatformServiceAccount oce-fixer
#     (.hypershell/platform/oce-fixer-psa.yaml).
#  2. hsctl apply a Gateway named oce-fix-<run>-<attempt>.
#  3. Mint an openshell-admin service account for it, log the openshell CLI in.
#  4. Load the Vertex key into the gateway's google-cloud provider. The key stays
#     on the gateway; the sandbox sees only a placeholder token.
#
# Usage: gateway-up.sh            (the workflow starts it in the background)
# Env:   OCE_GW_DIR               state dir; this script writes name, id, then
#                                 `ready` or `failed` (with the reason)
#        FLEET_API_URL, FLEET_KEYCLOAK_URL, FLEET_REALM, FLEET_AUD
#        OCE_VERTEX_KEY_FILE, ANTHROPIC_VERTEX_PROJECT_ID, CLOUD_ML_REGION
#        GATEWAY_PLACEMENT (default network/public,provider/ibm)
#        GATEWAY_EXCLUDED_PLACEMENT (default runtime/kata; "none" for none)
# Nothing secret is printed. gateway-down.sh deletes the gateway.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
: "${OCE_GW_DIR:?Set OCE_GW_DIR}"
: "${FLEET_API_URL:?}" "${FLEET_KEYCLOAK_URL:?}" "${FLEET_REALM:?}" "${FLEET_AUD:?}"
: "${OCE_VERTEX_KEY_FILE:?}" "${ANTHROPIC_VERTEX_PROJECT_ID:?}"
mkdir -p "$OCE_GW_DIR"
rm -f "$OCE_GW_DIR/ready" "$OCE_GW_DIR/failed"
fail() { echo "gateway-up: $*" >&2; printf '%s\n' "$*" > "$OCE_GW_DIR/failed"; exit 1; }
trap 'rc=$?; [ "$rc" = 0 ] || [ -e "$OCE_GW_DIR/failed" ] || printf "exit %s\n" "$rc" > "$OCE_GW_DIR/failed"' EXIT

relogin() {
  local f="$OCE_GW_DIR/kc-access"
  KEYCLOAK_URL=$FLEET_KEYCLOAK_URL REALM=$FLEET_REALM REQUESTER=ci-federation IDP_ALIAS=github-actions \
    bash "$ROOT/scripts/hosted/keyless-exchange.sh" "$f" || return 1
  hsctl login --token-file "$f" --url "$FLEET_API_URL" >/dev/null
  rm -f "$f"
}
relogin || fail "keyless exchange at hyp0 failed"

name="oce-fix-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
sel=$(printf '%s' "${GATEWAY_PLACEMENT:-network/public,provider/ibm}" | jq -R 'split(",")')
excl='[]'
ex=${GATEWAY_EXCLUDED_PLACEMENT:-runtime/kata}
[ "$ex" = none ] || excl=$(printf '%s' "$ex" | jq -R 'split(",") | map(select(length > 0))')
jq -nc --arg n "$name" --argjson sel "$sel" --argjson excl "$excl" \
  '{apiVersion:"hypershell.redhat.io/v1", kind:"Gateway", metadata:{name:$n},
    spec:{placement:({selector:$sel} + (if ($excl|length) > 0 then {excludedSelector:$excl} else {} end))}}' \
  | hsctl apply -f - -o json >/dev/null || fail "hsctl apply Gateway $name failed"
printf '%s\n' "$name" > "$OCE_GW_DIR/name"
id=$(hsctl list gateways -o json | jq -r --arg n "$name" '(.items//.)[] | select(.name==$n) | .id' | head -1)
[ -n "$id" ] || fail "could not resolve the id of gateway $name"
printf '%s\n' "$id" > "$OCE_GW_DIR/id"
echo "gateway-up: created $name ($id)"

ok=false
for i in $(seq 1 40); do
  if hsctl create serviceAccount --gateway-id "$id" --role openshell-admin \
       --name "${name}-admin" --output-file "$OCE_GW_DIR/gw-admin.json" 2>"$OCE_GW_DIR/sa.err"; then
    ok=true; echo "gateway-up: admin account ready at t=$((i * 15))s"; break
  fi
  grep -q gateway_not_ready "$OCE_GW_DIR/sa.err" || { tail -n 3 "$OCE_GW_DIR/sa.err" >&2; break; }
  [ $((i % 8)) -ne 0 ] || relogin || true
  sleep 15
done
[ "$ok" = true ] || fail "admin service account for $name not minted"

ok=false
for i in $(seq 1 30); do
  if python3 -I "$ROOT/scripts/hosted/gateway_login.py" --bundle "$OCE_GW_DIR/gw-admin.json" --gateway "$name" >/dev/null; then
    ok=true; break
  fi
  sleep 10
done
[ "$ok" = true ] || fail "openshell login to $name failed"
for i in $(seq 1 24); do
  openshell -g "$name" status >/dev/null 2>&1 && break
  sleep 15
done

python3 -I "$ROOT/scripts/hosted/vertex_provider.py" ensure --fullsend-dir "$ROOT/.fullsend" \
  --credentials-file "$OCE_VERTEX_KEY_FILE" --project "$ANTHROPIC_VERTEX_PROJECT_ID" \
  --region "${CLOUD_ML_REGION:-}" --gateway "$name" || fail "Vertex provider on $name failed"
: > "$OCE_GW_DIR/ready"
echo "gateway-up: $name ready"
