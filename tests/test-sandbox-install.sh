#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT
# A real token must never be accepted in the sandbox.
if KUBE_TOKEN=not-a-placeholder OCE_TEST_API_URL=https://c111-e.us-east.containers.cloud.ibm.com:31195 OCE_PREFIX=fs1 OCE_GATEWAY_IP=1.2.3.4 FULLSEND_OUTPUT_DIR="$D" bash "$ROOT/scripts/sandbox-install.sh" > "$D/out" 2>&1; then
  echo 'sandbox accepted a non-placeholder token' >&2; exit 1
fi
grep -q 'refusing non-placeholder' "$D/out"
# A token placeholder must not be sent to a different API host.
if KUBE_TOKEN=openshell:resolve:env:KUBE_TOKEN OCE_TEST_API_URL=https://example.com:31195 OCE_PREFIX=fs1 OCE_GATEWAY_IP=1.2.3.4 FULLSEND_OUTPUT_DIR="$D" bash "$ROOT/scripts/sandbox-install.sh" > "$D/out" 2>&1; then
  echo 'sandbox accepted an unexpected API endpoint' >&2; exit 1
fi
grep -q 'unexpected Kubernetes API endpoint' "$D/out"
# Cleanup must not delete an earlier install when ownership was never established.
mkdir -p "$D/work"
if ISSUE=1 WORK_DIR="$D/work" OCE_SANDBOX_MODE=yes bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup accepted an unowned install' >&2; exit 1
fi
jq -e '.gone == false and .reason == "install ownership was not established"' "$D/work/cleanup.json" >/dev/null
# An override must stay in the fs<digits> namespace.
if ISSUE=1 WORK_DIR="$D/work" OCE_TEST_PREFIX=fs1-other bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup accepted an invalid prefix override' >&2; exit 1
fi
grep -q 'bad prefix' "$D/out"
# Cleanup must revoke access before uninstalling, and only then delete identity resources.
mkdir -p "$D/bin"
cat > "$D/identity" <<'EOS'
#!/usr/bin/env bash
printf '%s\n' "$1" >> "$CLEANUP_CALLS"
[ "$1" != revoke ] || [ "${FAIL_REVOKE:-no}" != yes ]
EOS
cat > "$D/install" <<'EOS'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CLEANUP_CALLS"
[ "${FAIL_UNINSTALL:-no}" != yes ]
EOS
cat > "$D/bin/kubectl" <<'EOS'
#!/usr/bin/env bash
printf 'kubectl %s\n' "$*" >> "$CLEANUP_CALLS"
case "$*" in
  *'openclaw-enterprise.io/gateway='*) [ "${STUB_TENANT_PRESENT:-no}" != yes ] || printf '%s\n' 'namespace/oce-test-tenant' ;;
esac
exit 0
EOS
chmod +x "$D/identity" "$D/install" "$D/bin/kubectl"
export PATH="$D/bin:$PATH" CLEANUP_CALLS="$D/calls" KUBECONFIG="$D/kubeconfig"
export ISSUE=1 WORK_DIR="$D/work" OCE_SANDBOX_MODE=yes OCE_IDENTITY_SCRIPT="$D/identity" OCE_INSTALL_SCRIPT="$D/install"
touch "$WORK_DIR/owned-install" "$WORK_DIR/installer-token"
bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1
[ "$(sed -n '1,3p' "$CLEANUP_CALLS")" = "$(printf 'revoke\nuninstall all\ncleanup')" ]
grep -q 'get namespace fs1-system fs1-db fs1-bridge' "$CLEANUP_CALLS"
jq -e '.gone == true' "$WORK_DIR/cleanup.json" >/dev/null
[ ! -e "$WORK_DIR/installer-token" ]
# A tenant that remains after uninstall prevents a clean result.
printf '#!/usr/bin/env bash\nexit 0\n' > "$D/bin/sleep"; chmod +x "$D/bin/sleep"
: > "$CLEANUP_CALLS"
if STUB_TENANT_PRESENT=yes bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup accepted a remaining OCE tenant namespace' >&2; exit 1
fi
jq -e '.gone == false' "$WORK_DIR/cleanup.json" >/dev/null
rm "$D/bin/sleep"
: > "$CLEANUP_CALLS"
if FAIL_REVOKE=yes bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup proceeded after uncertain revocation' >&2; exit 1
fi
[ "$(cat "$CLEANUP_CALLS")" = revoke ]
jq -e '.gone == false and .reason == "installer identity revocation is uncertain"' "$WORK_DIR/cleanup.json" >/dev/null
: > "$CLEANUP_CALLS"
if FAIL_UNINSTALL=yes bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup proceeded after uninstall failure' >&2; exit 1
fi
[ "$(cat "$CLEANUP_CALLS")" = "$(printf 'revoke\nuninstall all')" ]
jq -e '.gone == false' "$WORK_DIR/cleanup.json" >/dev/null
# Cluster exclusions must include Pod and Service ranges and each node address.
cat > "$D/network.json" <<'EOS'
{"spec":{"clusterNetwork":[{"cidr":"10.128.0.0/14"}],"serviceNetwork":["172.30.0.0/16"]}}
EOS
cat > "$D/nodes.json" <<'EOS'
{"items":[{"spec":{"podCIDRs":["10.128.0.0/23"]},"status":{"addresses":[{"type":"InternalIP","address":"192.0.2.10"},{"type":"ExternalIP","address":"198.51.100.10"}]}}]}
EOS
python3 -I "$ROOT/scripts/cluster-exclusions.py" "$D/network.json" "$D/nodes.json" > "$D/exclusions.json"
jq -e 'sort == (["10.128.0.0/14","172.30.0.0/16","192.0.2.10/32","198.51.100.10/32"] | sort)' "$D/exclusions.json" >/dev/null
printf '{"items":[{"spec":{"podCIDRs":["10.1.0.0/24"]},"status":{"addresses":[{"type":"InternalIP","address":"192.0.2.10"}]}}]}\n' > "$D/nodes.json"
if python3 -I "$ROOT/scripts/cluster-exclusions.py" "$D/network.json" "$D/nodes.json" > /dev/null 2>&1; then
  echo 'node pod range outside cluster inventory accepted' >&2; exit 1
fi
printf '{"items":[{"status":{"addresses":[]}}]}\n' > "$D/nodes.json"
if python3 -I "$ROOT/scripts/cluster-exclusions.py" "$D/network.json" "$D/nodes.json" > /dev/null 2>&1; then
  echo 'incomplete cluster inventory accepted' >&2; exit 1
fi
# OCE releases use either a singular method or the newer methods array.
eval "$(sed -n '/^model_template_request() {/,/^}/p' "$ROOT/install-oce.sh")"
printf 'const StaticKeyDestinationsSchema = {};\n' > "$D/contract"
model_template_request "$D/contract" test-ns model.example.invalid > "$D/template.json"
jq -e 'all(.destinations[]; .method == "POST" and (has("methods")|not))' "$D/template.json" >/dev/null
printf 'const ExplicitDestinationsSchema = {};\n' > "$D/contract"
model_template_request "$D/contract" test-ns model.example.invalid > "$D/template.json"
jq -e 'all(.destinations[]; .methods == ["POST"] and (has("method")|not))' "$D/template.json" >/dev/null
printf 'unknown contract\n' > "$D/contract"
if model_template_request "$D/contract" test-ns model.example.invalid > /dev/null 2>&1; then
  echo 'unknown connection template contract accepted' >&2; exit 1
fi
# OpenShift re-encryption needs the private listener to accept a no-SNI handshake.
eval "$(sed -n '/^allow_reencrypt_callback() {/,/^}/p' "$ROOT/install-oce.sh")"
RUN_DIR="$D/route-run"; NS=fs1-system; mkdir -p "$RUN_DIR"
printf '{"host":"callback.example.invalid"}\n' > "$RUN_DIR/callback.json"
cat > "$D/gateway.json" <<'EOS'
{"metadata":{"generation":1},"spec":{"listeners":[{"name":"https","protocol":"HTTPS","hostname":"callback.example.invalid","tls":{"certificateRefs":[{"name":"occ-private-listener-tls"}]}}]},"status":{"conditions":[{"type":"Programmed","status":"True","observedGeneration":1}],"listeners":[{"name":"https","conditions":[{"type":"Accepted","status":"True","observedGeneration":1},{"type":"Programmed","status":"True","observedGeneration":1},{"type":"ResolvedRefs","status":"True","observedGeneration":1}]}]}}
EOS
k() {
  case "$*" in
    *'get gateway'*) cat "$D/gateway.json" ;;
    *'patch gateway'*)
      patch=${@: -1}
      printf '%s' "$patch" > "$D/gateway-patch.json"
      jq 'del(.spec.listeners[0].hostname) | .metadata.generation=2 | .status.conditions[0].observedGeneration=2 | (.status.listeners[0].conditions[].observedGeneration)=2' "$D/gateway.json" > "$D/gateway-next.json"
      mv "$D/gateway-next.json" "$D/gateway.json" ;;
    *) return 1 ;;
  esac
}
allow_reencrypt_callback
jq -e 'length == 3 and .[2] == {op:"remove",path:"/spec/listeners/0/hostname"}' "$D/gateway-patch.json" >/dev/null
jq -e '.spec.listeners[0].tls.certificateRefs[0].name == "occ-private-listener-tls" and (.spec.listeners[0] | has("hostname") | not)' "$D/gateway.json" >/dev/null
rm "$D/gateway-patch.json"
allow_reencrypt_callback
[ ! -e "$D/gateway-patch.json" ]
jq '.spec.listeners[0].hostname="unexpected.example.invalid"' "$D/gateway.json" > "$D/gateway-next.json"; mv "$D/gateway-next.json" "$D/gateway.json"
if allow_reencrypt_callback > /dev/null 2>&1; then echo 'unexpected gateway hostname accepted' >&2; exit 1; fi
[ ! -e "$D/gateway-patch.json" ]
jq 'del(.spec.listeners[0].hostname) | .status.listeners[0].conditions |= map(if .type == "ResolvedRefs" then .status="False" else . end)' "$D/gateway.json" > "$D/gateway-next.json"; mv "$D/gateway-next.json" "$D/gateway.json"
sleep() { :; }
if allow_reencrypt_callback > /dev/null 2>&1; then echo 'unresolved gateway certificate accepted' >&2; exit 1; fi
echo 'sandbox credential, endpoint and cleanup checks passed'
