#!/usr/bin/env bash
# Trusted runner phase for sandbox installs. Secrets never enter the sandbox
# through its environment or the provider's body rewriter, and the sandbox's
# Kubernetes identity cannot read them back (scripts/sandbox-identity.sh).
# Seed only the gateway credential, optional per-run login credential, and a
# per-run callback certificate. Never copy the cluster ingress wildcard key.
set -euo pipefail
set +x
umask 077
: "${KUBECONFIG:?Set the oce-test kubeconfig}"
: "${SA_FILE:?Set the gateway service-account bundle path}"
: "${SA_DESCRIPTOR:?Set the output path for the non-secret gateway descriptor}"
OCE_PREFIX=${OCE_PREFIX:-oce}
case "$OCE_PREFIX" in [a-z]*) ;; *) echo 'invalid OCE_PREFIX' >&2; exit 1;; esac
case "$OCE_PREFIX" in *[!a-z0-9-]*|*-|*--*) echo 'invalid OCE_PREFIX' >&2; exit 1;; esac
[ "${#OCE_PREFIX}" -le 16 ] || { echo 'OCE_PREFIX is too long' >&2; exit 1; }
[ -s "$SA_FILE" ] || { echo "missing gateway service-account bundle" >&2; exit 1; }
k() { kubectl --kubeconfig "$KUBECONFIG" "$@"; }
ctx=$(k config current-context)
case "$ctx" in *oce-test*|*dcghhsiw0ffa6kc095vg*) ;; *) echo 'refusing non-oce-test context' >&2; exit 1;; esac
k get clusterversion version -o name >/dev/null
ns="$OCE_PREFIX-system"
tmp=$(mktemp -d "${TMPDIR:-/tmp}/oce-seed.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
jq -erj '.credential.client_secret | strings | select(length > 0)' "$SA_FILE" > "$tmp/client-secret"
# Build a descriptor containing only the fields needed to render configuration.
jq -e '{name, gateway_id, gateway_name, credential: (.credential | {gateway_endpoint, token_endpoint, client_id, audience, scope, issuer, gateway_name})}' "$SA_FILE" > "$tmp/descriptor"
jq -e '.credential | .gateway_endpoint and .token_endpoint and .client_id and .audience' "$tmp/descriptor" >/dev/null
# The namespace normally exists already (sandbox-identity.sh prepare); never re-apply it, which would drop its labels.
k get namespace "$ns" -o name >/dev/null 2>&1 || k create namespace "$ns" >/dev/null
k -n "$ns" create secret generic occ-openshell-oidc --from-file=client-secret="$tmp/client-secret" --dry-run=client -o yaml | k -n "$ns" apply --server-side -f - >/dev/null
if [ -n "${KEYCLOAK_CLIENT_ID_FILE:-}${KEYCLOAK_CLIENT_SECRET_FILE:-}" ]; then
  : "${KEYCLOAK_CLIENT_ID_FILE:?Set both Keycloak file paths}"
  : "${KEYCLOAK_CLIENT_SECRET_FILE:?Set both Keycloak file paths}"
  [ -s "$KEYCLOAK_CLIENT_ID_FILE" ] && [ -s "$KEYCLOAK_CLIENT_SECRET_FILE" ] || { echo 'empty Keycloak input file' >&2; exit 1; }
  k -n "$ns" create secret generic occ-oidc-login --from-file=client-id="$KEYCLOAK_CLIENT_ID_FILE" --from-file=client-secret="$KEYCLOAK_CLIENT_SECRET_FILE" --dry-run=client -o yaml | k -n "$ns" apply --server-side -f - >/dev/null
fi
# Use a fresh backend certificate: the ingress router terminates public TLS and
# re-encrypts to this per-run certificate, never exposing the wildcard key.
sub=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
host=${OCE_CALLBACK_HOST:-$OCE_PREFIX-occ.$sub}
case "$host" in *".$sub") ;; *) echo 'invalid callback host' >&2; exit 1;; esac
ROOT=$(cd "$(dirname "$0")/.." && pwd)
bash "$ROOT/scripts/make-callback-cert.sh" "$host" "$tmp"
k -n "$ns" create secret tls occ-private-listener-tls --cert="$tmp/tls.crt" --key="$tmp/tls.key" --dry-run=client -o yaml | k -n "$ns" apply --server-side -f - >/dev/null
install -m 644 "$tmp/tls.crt" "$(dirname "$SA_DESCRIPTOR")/callback-ca.pem"
install -m 600 "$tmp/descriptor" "$SA_DESCRIPTOR"
printf 'Seeded secrets for %s and wrote gateway descriptor.\n' "$ns"
