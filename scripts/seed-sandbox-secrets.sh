#!/usr/bin/env bash
# Trusted runner phase for sandbox installs. Secrets never enter the sandbox
# through its environment or the provider's body rewriter, and the sandbox's
# Kubernetes identity cannot read them back (scripts/sandbox-identity.sh).
# Seeded Secrets: occ-openshell-oidc, oce-enmaas-seed, occ-oidc-login and
# occ-private-listener-tls. Keep policies/oce-installer-guard.yaml in step.
set -euo pipefail
set +x
umask 077
: "${KUBECONFIG:?Set the oce-test kubeconfig}"
: "${SA_FILE:?Set the gateway service-account bundle path}"
: "${ENMAAS_API_KEY_FILE:?Set the EnMaaS key file path}"
: "${SA_DESCRIPTOR:?Set the output path for the non-secret gateway descriptor}"
OCE_PREFIX=${OCE_PREFIX:-oce}
case "$OCE_PREFIX" in [a-z]*) ;; *) echo 'invalid OCE_PREFIX' >&2; exit 1;; esac
case "$OCE_PREFIX" in *[!a-z0-9-]*|*-|*--*) echo 'invalid OCE_PREFIX' >&2; exit 1;; esac
[ "${#OCE_PREFIX}" -le 16 ] || { echo 'OCE_PREFIX is too long' >&2; exit 1; }
for f in "$SA_FILE" "$ENMAAS_API_KEY_FILE"; do [ -s "$f" ] || { echo "missing input file: $f" >&2; exit 1; }; done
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
k -n "$ns" create secret generic oce-enmaas-seed --from-file=api-key="$ENMAAS_API_KEY_FILE" --dry-run=client -o yaml | k -n "$ns" apply --server-side -f - >/dev/null
if [ -n "${KEYCLOAK_CLIENT_ID_FILE:-}${KEYCLOAK_CLIENT_SECRET_FILE:-}" ]; then
  : "${KEYCLOAK_CLIENT_ID_FILE:?Set both Keycloak file paths}"
  : "${KEYCLOAK_CLIENT_SECRET_FILE:?Set both Keycloak file paths}"
  [ -s "$KEYCLOAK_CLIENT_ID_FILE" ] && [ -s "$KEYCLOAK_CLIENT_SECRET_FILE" ] || { echo 'empty Keycloak input file' >&2; exit 1; }
  k -n "$ns" create secret generic occ-oidc-login --from-file=client-id="$KEYCLOAK_CLIENT_ID_FILE" --from-file=client-secret="$KEYCLOAK_CLIENT_SECRET_FILE" --dry-run=client -o yaml | k -n "$ns" apply --server-side -f - >/dev/null
fi
# The cluster's ingress wildcard certificate and key, copied for OCE's private callback listener. The
# installer cannot read the source Secret in openshift-ingress, so the runner makes the copy.
cert=$(k -n openshift-ingress-operator get ingresscontroller default -o jsonpath='{.spec.defaultCertificate.name}')
[ -n "$cert" ] || { echo 'the default ingress controller has no custom certificate' >&2; exit 1; }
k -n openshift-ingress get secret "$cert" -o json |
  jq --arg ns "$ns" '{apiVersion:"v1",kind:"Secret",type:"kubernetes.io/tls",metadata:{name:"occ-private-listener-tls",namespace:$ns},data:{"tls.crt":.data["tls.crt"],"tls.key":.data["tls.key"]}}' |
  k apply --server-side --force-conflicts -f - >/dev/null
install -m 600 "$tmp/descriptor" "$SA_DESCRIPTOR"
printf 'Seeded secrets for %s and wrote gateway descriptor.\n' "$ns"
