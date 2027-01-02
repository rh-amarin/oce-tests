#!/usr/bin/env bash
# Tests of the sandbox's narrow Kubernetes identity (no cluster, no secrets):
# the RBAC the runner creates, the admission guard file, the chart split, the
# runner script with a stubbed kubectl, and the places install-oce.sh may read Secrets.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
pass=0; failn=0
ok() { pass=$((pass + 1)); echo "ok   $*"; }
bad() { failn=$((failn + 1)); echo "FAIL $*"; }
check() { local name=$1; shift; if "$@"; then ok "$name"; else bad "$name"; fi; }
jqq() { jq "$@" > /dev/null; }
ID=$ROOT/scripts/sandbox-identity.sh

# ---------------------------------------------------------------- RBAC as rendered
OCE_PREFIX=fs7 bash "$ID" render | yq -o=json -I=0 '.' | jq -s '.' > "$TMP/rbac.json"
check "RBAC: renders objects" jqq -e 'length > 10' "$TMP/rbac.json"
rules='[.[] | select(.kind=="Role" or .kind=="ClusterRole") | .metadata as $m | .rules[] | . + {holder: (($m.namespace // "cluster") + "/" + $m.name)}]'
check "RBAC: no get, list or watch on Secrets (or wildcard) anywhere" \
  jqq -e "$rules | map(select(((.resources // []) | any(. == \"secrets\" or . == \"*\")) and ((.verbs // []) | any(. == \"get\" or . == \"list\" or . == \"watch\" or . == \"*\")))) | length == 0" "$TMP/rbac.json" 
check "RBAC: Secret verbs are only create, update, patch, delete" \
  jqq -e "$rules | map(select((.resources // []) | any(. == \"secrets\"))) | all(.[]; (.verbs - [\"create\",\"update\",\"patch\",\"delete\"]) == [])" "$TMP/rbac.json" 
check "RBAC: Secrets can be written in the three run namespaces" \
  jqq -e "$rules | map(select((.resources // []) | any(. == \"secrets\")) | .holder) | sort == [\"fs7-bridge/fs7-installer\",\"fs7-db/fs7-installer\",\"fs7-system/fs7-installer\"]" "$TMP/rbac.json" 
check "RBAC: no exec, attach, port-forward or proxy" \
  jqq -e "$rules | map(select((.resources // []) | any(test(\"^(pods/(exec|attach|portforward|proxy|ephemeralcontainers)|services/proxy|nodes/proxy)\$\") or . == \"*\"))) | length == 0" "$TMP/rbac.json" 
check "RBAC: no wildcard verbs or resources, no escalate or impersonate" \
  jqq -e "$rules | map(select(((.verbs // []) | any(. == \"*\" or . == \"escalate\" or . == \"impersonate\")) or ((.resources // []) | any(. == \"*\")) or ((.apiGroups // []) | any(. == \"*\")))) | length == 0" "$TMP/rbac.json" 
check "RBAC: pods and logs are read-only" \
  jqq -e "$rules | map(select((.resources // []) | any(. == \"pods\" or . == \"pods/log\"))) | all(.[]; (.verbs - [\"get\",\"list\",\"watch\"]) == [])" "$TMP/rbac.json" 
check "RBAC: bind is limited to this run's tenant roles and the SCC role" \
  jqq -e "$rules | map(select((.verbs // []) | any(. == \"bind\"))) | all(.[]; .resourceNames == [\"fs7-openclaw-tenant-api\",\"fs7-openclaw-tenant-configuration\",\"fs7-openclaw-tenant-worker\",\"system:openshift:scc:nonroot-v2\"])" "$TMP/rbac.json" 
check "RBAC: Roles exist only in the run namespaces and shared system namespaces" \
  jqq -e '[.[] | select(.kind=="Role") | .metadata.namespace] | unique | map(select(test("^(fs7-system|fs7-db|fs7-bridge|envoy-gateway-system|oce-installation-secrets-[0-9a-f]+)$") | not)) | length == 0' "$TMP/rbac.json" 
check "RBAC: cluster-wide writes are RoleBindings, NetworkPolicies, or named adopted objects" \
  jqq -e '[.[] | select(.kind=="ClusterRole") | .rules[] | select((.verbs // []) | any(. == "create" or . == "update" or . == "patch" or . == "delete")) | select((.resourceNames // []) == []) | .resources[]] | unique | sort == ["networkpolicies","rolebindings"]' "$TMP/rbac.json"
check "RBAC: every object is labelled for cleanup" \
  jqq -e 'all(.[]; .metadata.labels["oce-test-install"] == "fs7")' "$TMP/rbac.json" 
check "RBAC: every binding names the installer ServiceAccount only" \
  jqq -e '[.[] | select(.kind=="RoleBinding" or .kind=="ClusterRoleBinding") | .subjects[]] | all(.[]; .kind=="ServiceAccount" and .name=="fs7-installer" and .namespace=="fs7-system")' "$TMP/rbac.json"
# the installation-secrets namespace name follows the chart's rule (sha256 of "<namespace>/<release>", 15 hex)
want="oce-installation-secrets-$(printf '%s/%s' fs7-system fs7 | openssl dgst -sha256 -r | cut -c1-15)"
check "RBAC: installation-secrets namespace follows the chart's name rule" jqq -e --arg w "$want" 'any(.[]; .kind=="Role" and .metadata.namespace==$w)' "$TMP/rbac.json"

# ---------------------------------------------------------------- prefix validation
for bad in oce fs fsx 1 'fs1;id' fs12345678901234567 FS1; do
  rc=0; OCE_PREFIX=$bad bash "$ID" render >/dev/null 2>&1 || rc=$?
  check "prefix '$bad' is refused" [ "$rc" != 0 ]
done

# ---------------------------------------------------------------- admission guard file
G=$ROOT/policies/oce-installer-guard.yaml
yq -o=json -I=0 '.' "$G" | jq -s '.' > "$TMP/guard.json"
check "guard: two policies, each with a binding that denies" \
  jqq -e '([.[]|select(.kind=="ValidatingAdmissionPolicy")]|length)==2 and ([.[]|select(.kind=="ValidatingAdmissionPolicyBinding")]|length)==2 and all(.[]|select(.kind=="ValidatingAdmissionPolicyBinding"); .spec.validationActions==["Deny"])' "$TMP/guard.json" 
check "guard: fails closed" jqq -e 'all(.[]|select(.kind=="ValidatingAdmissionPolicy"); .spec.failurePolicy=="Fail")' "$TMP/guard.json" 
check "guard: applies only to installer ServiceAccounts" \
  jqq -e 'all(.[]|select(.kind=="ValidatingAdmissionPolicy"); .spec.matchConditions|length==1 and (.[0].expression|contains("^system:serviceaccount:fs[0-9]+-system:fs[0-9]+-installer$")))' "$TMP/guard.json" 
check "guard: covers Pod, Deployment, StatefulSet, DaemonSet, ReplicaSet, ReplicationController, Job, CronJob" \
  jqq -e '[.[]|select(.metadata.name=="oce-installer-secret-guard" and .kind=="ValidatingAdmissionPolicy")|.spec.matchConstraints.resourceRules[].resources[]]|sort==["cronjobs","daemonsets","deployments","jobs","pods","replicasets","replicationcontrollers","statefulsets"]' "$TMP/guard.json"
check "guard: Quay images require exact trusted namespace annotations" \
  jqq -e '[.[]|select(.metadata.name=="oce-installer-secret-guard" and .kind=="ValidatingAdmissionPolicy")|.spec.variables[]|select(.name=="ociShape")|.expression][0] | contains("request.namespace == request.userInfo.username.split") and contains("quay[.]io/amarin/oce-tests@sha256:") and contains("controller-image") and contains("runtime-image") and contains("c.image == namespaceObject.metadata.annotations")' "$TMP/guard.json"
seeded_in_policy=$(jq -r '.[]|select(.metadata.name=="oce-installer-secret-guard" and .kind=="ValidatingAdmissionPolicy")|.spec.variables[]|select(.name=="seeded")|.expression' "$TMP/guard.json" | tr -d "[]',")
seeded_in_script=$(grep '^SEEDED_SECRETS=' "$ID" | sed 's/^SEEDED_SECRETS="//; s/"$//')
check "guard: seeded Secret list matches sandbox-identity.sh" [ "$(printf '%s\n' $seeded_in_policy | sort | tr '\n' ' ')" = "$(printf '%s\n' $seeded_in_script | sort | tr '\n' ' ')" ]
for n in occ-openshell-oidc occ-oidc-login occ-private-listener-tls; do
  check "guard: seeded Secret $n is created by the runner" grep -q "$n" "$ROOT/scripts/seed-sandbox-secrets.sh" "$ROOT/scripts/install-fullsend.sh"
done

# ---------------------------------------------------------------- chart split
OUT=$TMP/split-out.json; bash "$ROOT/scripts/chart-split.sh" outside fs7-system fs7 fs7 < "$HERE/fixtures/chart-rendered.yaml" > "$OUT"
check "split outside: cluster-scoped objects and objects in other namespaces" \
  jqq -e '[.items[]|.kind+"/"+.metadata.name]|sort==["ClusterRole/fs7-openclaw-tenant-api","ClusterRoleBinding/fs7-openclaw-api-namespaces","Namespace/oce-installation-secrets-abc","NetworkPolicy/fs7-envoy-dataplane","Role/occ-api-installation-secrets"]' "$OUT" 
check "split outside: Helm adoption metadata and cleanup label" \
  jqq -e 'all(.items[]; .metadata.labels["app.kubernetes.io/managed-by"]=="Helm" and .metadata.labels["oce-test-install"]=="fs7" and .metadata.annotations["meta.helm.sh/release-name"]=="fs7" and .metadata.annotations["meta.helm.sh/release-namespace"]=="fs7-system")' "$OUT"
IN=$TMP/split-in.json; bash "$ROOT/scripts/chart-split.sh" inside fs7-system < "$HERE/fixtures/chart-rendered.yaml" > "$IN"
check "split inside: namespaced objects of the release only" jqq -e '[.items[]|.kind]|sort==["Deployment","Gateway","NetworkPolicy"]' "$IN"

# ---------------------------------------------------------------- runner script with a stubbed kubectl
S=$TMP/stub; mkdir -p "$S/bin"
cat > "$S/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
# Records every call; answers only what the runner script asks.
printf '%s\n' "$*" >> "$STUB_LOG"
case "$*" in
  *"config current-context"*) echo "${STUB_CONTEXT:-oce-test}";;
  *"version -o json"*) echo '{"serverVersion":{"major":"1","minor":"35"}}';;
  *"get nodes -o name"*) echo node/a; echo node/b;;
  *"get gatewayclass eg"*) echo GatewayClassUID123;;
  *"get serviceaccounts"*)
    owner=GatewayClassUID123
    [ "${STUB_BAD_OWNER:-no}" != yes ] || owner=wrong
    jq -n --arg owner "$owner" '{items:[{metadata:{name:"envoy-fs7-proxy-123",namespace:"envoy-gateway-system",labels:{"app.kubernetes.io/component":"proxy","app.kubernetes.io/managed-by":"envoy-gateway","gateway.envoyproxy.io/owning-gateway-name":"oce-agent-gateways","gateway.envoyproxy.io/owning-gateway-namespace":"fs7-system"},ownerReferences:[{kind:"GatewayClass",name:"eg",uid:$owner}]}}]}' ;;
  *"create -f -"*) cat > "$STUB_CAPTURE";;
  *"-o json"*"validatingadmissionpolicy"*|*"validatingadmissionpolicy"*"-o json"*) echo '{"status":{"observedGeneration":1,"typeChecking":{}}}';;
  *"create token"*) echo "stub-token-value";;
  *"create namespace"*"--dry-run=client"*) printf 'apiVersion: v1\nkind: Namespace\nmetadata:\n  name: x\n';;
  *"label --local"*) cat;;
  *"create rolebinding"*"--dry-run=client"*) printf 'kind: RoleBinding\n';;
  *"apply"*) cat >/dev/null;;
esac
exit 0
STUB
chmod +x "$S/bin/kubectl"
export STUB_LOG=$S/log STUB_CAPTURE=$S/captured.yaml
run_id() { : > "$STUB_LOG"; PATH="$S/bin:$PATH" KUBECONFIG=/dev/null OCE_PREFIX=fs7 TOKEN_FILE=$S/token bash "$ID" "$@" > "$S/out" 2>&1; }
run_id prepare; rc=$?
check "prepare: succeeds with a stubbed cluster" [ "$rc" = 0 ]
check "prepare: applies the admission guard before minting the token" \
  [ "$(grep -in 'validatingadmissionpolicy\|oce-installer-secret-guard' "$STUB_LOG" | head -1 | cut -d: -f1)" -lt "$(grep -n 'create token' "$STUB_LOG" | head -1 | cut -d: -f1)" ]
check "prepare: mints a 2h token for fs7-installer" grep -q 'create token fs7-installer --duration=2h' "$STUB_LOG"
check "prepare: writes the token file with mode 0600" [ "$(cat "$S/token")" = stub-token-value -a "$(stat -c %a "$S/token" 2>/dev/null || stat -f %Lp "$S/token")" = 600 ]
check "prepare: does not modify node labels" sh -c "! grep -q 'label node/' '$STUB_LOG'"
check "prepare: creates the three namespaces" sh -c "[ \$(grep -c 'create namespace fs7-' '$STUB_LOG') = 3 ]"
check "prepare: SCC binding is limited to this run's namespaces" sh -c "grep -q 'create rolebinding oce-nonroot-v2' '$STUB_LOG' && ! grep -q 'system:serviceaccounts:envoy-gateway-system' '$STUB_LOG'"
check "prepare: DNS policy selects only this run's proxy" grep -q 'gateway.envoyproxy.io/owning-gateway-namespace: fs7-system' "$STUB_CAPTURE"
digest=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
OCE_CUSTOM_BUILD=yes OCE_CONTROLLER_IMAGE="quay.io/amarin/oce-tests@sha256:$digest" OCE_RUNTIME_IMAGE="quay.io/amarin/oce-tests@sha256:$digest" run_id prepare; rc=$?
check "prepare: binds custom images to the run namespace" sh -c "[ '$rc' = 0 ] && grep -q 'annotate namespace fs7-system oce-tests.rh-amarin.io/controller-image=quay.io/amarin/oce-tests@sha256:' '$STUB_LOG'"
OCE_CUSTOM_BUILD=yes OCE_CONTROLLER_IMAGE='quay.io/other/image:latest' OCE_RUNTIME_IMAGE="quay.io/amarin/oce-tests@sha256:$digest" run_id prepare; rc=$?
check "prepare: refuses an unpinned or unapproved image before writes" sh -c "[ '$rc' != 0 ] && ! grep -E 'apply|create namespace|annotate namespace' '$STUB_LOG'"
ENVOY_READY_FILE=$S/envoy-ready OCE_ENVOY_WATCH_ATTEMPTS=1 run_id watch-envoy; rc=$?
check "watch: binds the exact controller-owned proxy account" sh -c "[ '$rc' = 0 ] && grep -q -- '--serviceaccount=envoy-gateway-system:envoy-fs7-proxy-123' '$STUB_LOG' && [ \"\$(cat '$S/envoy-ready')\" = envoy-fs7-proxy-123 ]"
rm -f "$S/envoy-ready"
STUB_BAD_OWNER=yes ENVOY_READY_FILE=$S/envoy-ready OCE_ENVOY_WATCH_ATTEMPTS=1 run_id watch-envoy; rc=$?
check "watch: rejects a proxy without the trusted GatewayClass owner" sh -c "[ '$rc' != 0 ] && [ ! -e '$S/envoy-ready' ] && ! grep -q 'create rolebinding fs7-envoy-proxy' '$STUB_LOG'"
check "prepare: never reads a Secret" sh -c "! grep -E 'get secrets?( |$)' '$STUB_LOG'"
STUB_CONTEXT=prod run_id prepare; rc=$?
check "prepare: refuses a context that is not oce-test" [ "$rc" != 0 ]
check "prepare: nothing written for a wrong context" sh -c "! grep -E 'apply|create token' '$STUB_LOG'"
run_id cleanup; rc=$?
check "cleanup: succeeds" [ "$rc" = 0 ]
check "cleanup: deletes the ServiceAccount first" [ "$(sed -n 1,3p "$STUB_LOG" | grep -c 'delete serviceaccount fs7-installer')" = 1 ] 
check "cleanup: deletes by this prefix's label only" sh -c "grep -q 'delete clusterrolebinding,clusterrole -l oce-test-install=fs7' '$STUB_LOG' && ! grep -E -- '--all|-A( |\$)' '$STUB_LOG'"
check "cleanup: removes the bindings it made in shared namespaces" sh -c "[ \$(grep -c 'delete rolebinding,role -l oce-test-install=fs7' '$STUB_LOG') = 4 ]"
check "cleanup: removes only run-labelled Envoy network policies" grep -q 'delete networkpolicy -l oce-test-install=fs7' "$STUB_LOG"

check "verify: names subresources with --subresource (pods/exec as one word matches the pods rule)" grep -q -- '--subresource=' "$ID"

# ---------------------------------------------------------------- Secret reads in install-oce.sh
# Every `get secret` must be in a reviewed place. A new one in sandbox code fails this test.
allowed='non-sandbox callback copy|runner post-sandbox state|stage_route|uninstall_oce'
reads=$(grep -nE 'get secrets?([[:space:]]|$)' "$ROOT/install-oce.sh" | sed 's/^[0-9]*://')
check "install-oce.sh: only reviewed Secret reads" [ "$(printf '%s\n' "$reads" | grep -vcE 'openshift-ingress get secret "\$cert"|occ-bootstrap-credentials -o json|k -n "\$NS" get secret -o json \| jq -r|get rolebinding oce-api-secrets')" = 0 ]
check "install-oce.sh: sandbox mode uses the ConfigMap Helm store" grep -q 'if sandbox; then export HELM_DRIVER=configmap; fi' "$ROOT/install-oce.sh"
check "install-oce.sh: no seeded-key Job mode remains" sh -c "! grep -rE 'request-seeded|OCE_SEEDED_REQUEST|__OCE_SEEDED_ENMAAS__|oce-seed' '$ROOT/install-oce.sh' '$ROOT/scripts/oce-helper-jobs.sh' '$ROOT/scripts/oce-sandbox-kube.sh'"
check "oce-sandbox-kube.sh: never reads a Secret" sh -c "! grep -E 'get secrets?( |\$)|-o json.*secret' '$ROOT/scripts/oce-sandbox-kube.sh'"
check "oce-sandbox-kube.sh: Secret write uses server-side apply and prints no data" grep -q 'apply --server-side --force-conflicts --field-manager=oce-sandbox-installer' "$ROOT/scripts/oce-sandbox-kube.sh"
for n in occ-openshell-oidc oce-enmaas-seed occ-oidc-login occ-private-listener-tls; do
  check "helper Jobs and sandbox code never mount seeded Secret $n" sh -c "! grep -q '$n' '$ROOT/scripts/oce-helper-jobs.sh' '$ROOT/scripts/oce-sandbox-kube.sh' '$ROOT/scripts/sandbox-install.sh'"
done

echo
echo "$pass passed, $failn failed"
[ "$failn" = 0 ]
