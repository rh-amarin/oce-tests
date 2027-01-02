#!/usr/bin/env bash
# Trusted runner phase: give the sandboxed installer a narrow Kubernetes identity.
#
#   sandbox-identity.sh render            print the RBAC manifests (no cluster access)
#   sandbox-identity.sh prepare           cluster-wide work and the installer identity
#   sandbox-identity.sh chart-scope       pre-create the Helm chart's cluster-scoped objects
#   sandbox-identity.sh token FILE        mint the installer token into FILE (mode 0600)
#   sandbox-identity.sh verify            check the installer cannot read Secrets (needs the token file)
#   sandbox-identity.sh cleanup           delete the identity and everything labelled for this prefix
#
# Environment:
#   KUBECONFIG    the runner's admin kubeconfig for oce-test (every command except render)
#   OCE_PREFIX    fs<number>, at most 16 characters
#   RUN_DIR       install-oce.sh state of the runner (chart-scope needs versions.json and oce-src)
#   TOKEN_FILE    where `prepare` writes the token (default $WORK_DIR/installer-token)
#   TOKEN_DURATION  default 2h
#
# Why this exists: the sandbox must install OCE but never read the Secrets the
# runner seeds. Hiding the bearer token (OpenShell provider) does not limit what
# the token can read, so the token is a ServiceAccount with no Secret read access
# (policies/oce-installer-rbac.tmpl.yaml) plus an admission guard against the
# "mount the Secret in a pod" route (policies/oce-installer-guard.yaml).
# Works on macOS bash 3.2.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
POLICY_DIR=${POLICY_DIR:-$ROOT/policies}
# Keep in step with the `seeded` variable of policies/oce-installer-guard.yaml.
SEEDED_SECRETS="occ-openshell-oidc oce-enmaas-seed occ-oidc-login occ-private-listener-tls"
OCE_PREFIX=${OCE_PREFIX:-}
case "$OCE_PREFIX" in fs[0-9]*) ;; *) echo 'error: OCE_PREFIX must be fs<number>' >&2; exit 2;; esac
case "$OCE_PREFIX" in *[!a-z0-9]*) echo 'error: invalid OCE_PREFIX' >&2; exit 2;; esac
[ "${#OCE_PREFIX}" -le 16 ] || { echo 'error: OCE_PREFIX is too long' >&2; exit 2; }
P=$OCE_PREFIX
NS=$P-system; DB_NS=$P-db; BRIDGE_NS=$P-bridge
SA=$P-installer
say() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
k() { kubectl --kubeconfig "$KUBECONFIG" "$@"; }

render_rbac() {
  sed "s/__PREFIX__/$P/g" "$POLICY_DIR/oce-installer-rbac.tmpl.yaml"
  local n
  for n in "$NS" "$DB_NS" "$BRIDGE_NS"; do
    sed -e "s/__PREFIX__/$P/g" -e "s/__NS__/$n/g" "$POLICY_DIR/oce-installer-ns.tmpl.yaml"
  done
  # The chart's installation-secrets namespace: the installer may only look at
  # the chart's Roles and RoleBindings there (Helm adopts what the runner made).
  local isn; isn=$(installation_secret_namespace)
  cat <<YAML
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: $P-installer
  namespace: $isn
  labels: {oce-test-install: $P}
rules:
- apiGroups: [rbac.authorization.k8s.io]
  resources: [roles, rolebindings]
  verbs: [get, list, watch, patch, update]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: $P-installer
  namespace: $isn
  labels: {oce-test-install: $P}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: $P-installer}
subjects: [{kind: ServiceAccount, name: $SA, namespace: $NS}]
---
# Helm adopts the chart's cluster-scoped objects (created by chart-scope): it
# must be able to read and, with Helm 4's server-side apply, re-apply exactly those.
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: $P-installer-adopt
  labels: {oce-test-install: $P}
rules:
- apiGroups: [rbac.authorization.k8s.io]
  resources: [clusterroles, clusterrolebindings]
  resourceNames: [$(chart_cluster_names)]
  verbs: [get, patch, update]
# Helm's --wait lists every kind of the release before it checks readiness.
- apiGroups: [rbac.authorization.k8s.io]
  resources: [clusterroles, clusterrolebindings]
  verbs: [list, watch]
- apiGroups: [""]
  resources: [namespaces]
  resourceNames: [$isn]
  verbs: [get, patch, update]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: $P-installer-adopt
  labels: {oce-test-install: $P}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: $P-installer-adopt}
subjects: [{kind: ServiceAccount, name: $SA, namespace: $NS}]
YAML
}

# The chart names its installation-secrets namespace from namespace and release:
# oce-installation-secrets-<first 15 hex of sha256("<namespace>/<release>")>.
installation_secret_namespace() {
  local h
  h=$(printf '%s/%s' "$NS" "$P" | openssl dgst -sha256 -r | cut -c1-15)
  printf 'oce-installation-secrets-%s' "$h"
}
# The six ClusterRoles and two ClusterRoleBindings the chart creates for release $P.
chart_cluster_names() {
  local r out="" n
  for r in openclaw-namespace-observer openclaw-namespace-worker openclaw-tenant-worker openclaw-tenant-api openclaw-tenant-configuration openclaw-gateway-observer openclaw-worker-namespaces openclaw-api-namespaces; do
    out="$out${out:+, }$P-$r"
  done
  printf '%s' "$out"
}

require_admin() {
  : "${KUBECONFIG:?Set the runner kubeconfig for oce-test}"
  local ctx; ctx=$(k config current-context)
  case "$ctx" in *oce-test*|*dcghhsiw0ffa6kc095vg*) ;; *) die "context '$ctx' is not oce-test";; esac
}

apply() { k apply --server-side --force-conflicts -f - >/dev/null; }

cmd_prepare() {
  require_admin
  if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
    [[ "${OCE_CONTROLLER_IMAGE:-}" =~ ^quay\.io/amarin/oce-tests@sha256:[0-9a-f]{64}$ ]] || die "invalid custom controller image"
    [[ "${OCE_RUNTIME_IMAGE:-}" =~ ^quay\.io/amarin/oce-tests@sha256:[0-9a-f]{64}$ ]] || die "invalid custom runtime image"
  fi
  local v minor
  v=$(k version -o json | jq -r '.serverVersion.minor' | tr -dc 0-9)
  minor=${v:-0}
  [ "$minor" -ge 30 ] || die "ValidatingAdmissionPolicy needs Kubernetes 1.30 or newer (server minor $minor)"
  say "verifying the pre-provisioned admission guard"
  # This is shared cluster policy. A test must not replace or create it.
  k diff -f "$POLICY_DIR/oce-installer-guard.yaml" >/dev/null ||
    die "shared admission guard is absent or differs; reconcile it before running tests"
  cmd_guard_ready
  say "namespaces"
  local n
  for n in "$NS" "$DB_NS" "$BRIDGE_NS"; do
    k create namespace "$n" --dry-run=client -o yaml | k label --local -f - "oce-test-install=$P" -o yaml | apply
  done
  # Only the trusted runner can set these namespace annotations. The installer
  # has no namespace write access, so it cannot substitute a different image.
  if [ "${OCE_CUSTOM_BUILD:-no}" = yes ]; then
    k annotate namespace "$NS" "oce-tests.rh-amarin.io/controller-image=$OCE_CONTROLLER_IMAGE" \
      "oce-tests.rh-amarin.io/runtime-image=$OCE_RUNTIME_IMAGE" --overwrite >/dev/null
  fi
  say "SCC access (nonroot-v2) for the OCE, database, bridge and Envoy pods"
  k -n "$NS" create rolebinding oce-nonroot-v2 --clusterrole=system:openshift:scc:nonroot-v2 \
    --group="system:serviceaccounts:$NS" --dry-run=client -o yaml | apply
  k -n "$DB_NS" create rolebinding postgres-nonroot-v2 --clusterrole=system:openshift:scc:nonroot-v2 \
    --serviceaccount="$DB_NS:default" --dry-run=client -o yaml | apply
  k -n "$BRIDGE_NS" create rolebinding bridge-nonroot-v2 --clusterrole=system:openshift:scc:nonroot-v2 \
    --group="system:serviceaccounts:$BRIDGE_NS" --dry-run=client -o yaml | apply
  # DNS access is scoped to the proxy belonging to this installation.
  k -n envoy-gateway-system create -f - >/dev/null <<YAML
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: $P-envoy-dns, namespace: envoy-gateway-system, labels: {oce-test-install: $P}}
spec:
  podSelector:
    matchLabels: {app.kubernetes.io/component: proxy, gateway.envoyproxy.io/owning-gateway-name: oce-agent-gateways, gateway.envoyproxy.io/owning-gateway-namespace: $NS}
  policyTypes: [Egress]
  egress:
  - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: openshift-dns}}}]
    ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}, {protocol: UDP, port: 5353}, {protocol: TCP, port: 5353}]
YAML
  say "installer ServiceAccount $SA and its Roles"
  # The installation-secrets namespace belongs to the chart's objects (chart-scope), created here so
  # the installer's Role in it can exist.
  k create namespace "$(installation_secret_namespace)" --dry-run=client -o yaml | k label --local -f - "oce-test-install=$P" -o yaml | apply
  render_rbac | apply
  say "installer identity ready"
}

# Envoy Gateway creates its proxy ServiceAccount only after the chart's Gateway
# exists. Grant SCC use to that single controller-owned identity, not to the
# shared namespace's entire service-account group.
cmd_watch_envoy() {
  require_admin
  : "${ENVOY_READY_FILE:?}"
  local gc_uid items count account attempt=0
  gc_uid=$(k get gatewayclass eg -o jsonpath='{.metadata.uid}')
  case "$gc_uid" in ''|*[!A-Za-z0-9-]*) die "invalid GatewayClass identity";; esac
  while [ "$attempt" -lt "${OCE_ENVOY_WATCH_ATTEMPTS:-600}" ]; do
    [ -z "${OCE_WATCH_STOP:-}" ] || [ ! -e "$OCE_WATCH_STOP" ] || return 0
    items=$(k -n envoy-gateway-system get serviceaccounts \
      -l "app.kubernetes.io/component=proxy,app.kubernetes.io/managed-by=envoy-gateway,gateway.envoyproxy.io/owning-gateway-name=oce-agent-gateways,gateway.envoyproxy.io/owning-gateway-namespace=$NS" -o json) || die "could not inspect proxy identity"
    count=$(printf '%s' "$items" | jq -er '.items | length') || die "invalid proxy identity listing"
    [ "$count" -le 1 ] || die "multiple proxy identities match this installation"
    if [ "$count" = 1 ]; then
      account=$(printf '%s' "$items" | jq -er --arg ns "$NS" --arg uid "$gc_uid" '
        .items[0] | select(.metadata.namespace == "envoy-gateway-system") |
        select(.metadata.labels["app.kubernetes.io/component"] == "proxy") |
        select(.metadata.labels["app.kubernetes.io/managed-by"] == "envoy-gateway") |
        select(.metadata.labels["gateway.envoyproxy.io/owning-gateway-name"] == "oce-agent-gateways") |
        select(.metadata.labels["gateway.envoyproxy.io/owning-gateway-namespace"] == $ns) |
        select(any(.metadata.ownerReferences[]?; .kind == "GatewayClass" and .name == "eg" and .uid == $uid)) |
        .metadata.name | select(test("^envoy-[a-z0-9-]+$"))') || die "proxy identity is not controller-owned"
      k -n envoy-gateway-system create rolebinding "$P-envoy-proxy" \
        --clusterrole=system:openshift:scc:nonroot-v2 --serviceaccount="envoy-gateway-system:$account" \
        --dry-run=client -o yaml | k label --local -f - "oce-test-install=$P" -o yaml | k create -f - >/dev/null
      printf '%s\n' "$account" > "$ENVOY_READY_FILE"
      return 0
    fi
    attempt=$((attempt + 1)); sleep 3
  done
  die "proxy service account did not appear"
}

# The policy exists, has no type-check errors and its bindings are present.
cmd_guard_ready() {
  require_admin
  local p tries=0 errs
  for p in oce-installer-secret-guard oce-installer-scope-guard; do
    k get validatingadmissionpolicy "$p" -o name >/dev/null || die "policy $p is missing"
    k get validatingadmissionpolicybinding "$p" -o name >/dev/null || die "binding $p is missing"
    while :; do
      errs=$(k get validatingadmissionpolicy "$p" -o json | jq -r '[.status.typeChecking.expressionWarnings[]?.warning] | join("; ")')
      [ -z "$errs" ] || die "policy $p has type-check warnings: $errs"
      # Wait for the type checker to run (status.observedGeneration set).
      if [ "$(k get validatingadmissionpolicy "$p" -o json | jq -r '.status.observedGeneration // 0 | . >= 1')" = true ]; then break; fi
      tries=$((tries + 1)); [ "$tries" -le 30 ] || die "policy $p was not observed by the API server"
      sleep 2
    done
  done
}

cmd_token() {
  require_admin
  local out=${1:?token file}
  local dur=${TOKEN_DURATION:-2h}
  k -n "$NS" get sa "$SA" -o name >/dev/null || die "run prepare first"
  k -n "$NS" create token "$SA" --duration="$dur" > "$out.tmp"
  [ -s "$out.tmp" ] || { rm -f "$out.tmp"; die "empty token"; }
  mv "$out.tmp" "$out"; chmod 600 "$out"
  say "installer token written (valid $dur)"
}

# Checks with the installer's own token: Secrets unreadable, exec refused.
cmd_verify() {
  : "${KUBECONFIG:?}"; local tokfile=${1:-${TOKEN_FILE:-}}
  [ -s "$tokfile" ] || die "need the token file"
  local server; server=$(k config view --minify -o jsonpath='{.clusters[0].cluster.server}')
  local ik=(kubectl --server "$server" --token "$(cat "$tokfile")" --kubeconfig /dev/null)
  local n verb res
  for n in "$NS" "$DB_NS" "$BRIDGE_NS"; do
    for verb in get list watch; do
      if "${ik[@]}" auth can-i "$verb" secrets -n "$n" 2>/dev/null | grep -qx yes; then die "installer can $verb secrets in $n"; fi
    done
    # "pods/exec" as one word is read as a resource named pods/exec and matches the rule for pods,
    # so a subresource must be named with --subresource.
    for res in pods/exec pods/attach pods/portforward services/proxy pods/proxy; do
      for verb in create get; do
        if "${ik[@]}" auth can-i "$verb" "${res%%/*}" --subresource="${res#*/}" -n "$n" 2>/dev/null | grep -qx yes; then die "installer can $verb $res in $n"; fi
      done
    done
  done
  if "${ik[@]}" auth can-i get secrets --all-namespaces 2>/dev/null | grep -qx yes; then die "installer can read Secrets cluster-wide"; fi
  say "installer cannot read Secrets or exec into Pods"
}

# Pre-create the chart's objects that a namespaced installer cannot create:
# cluster-scoped objects and objects in other namespaces. Helm adopts them.
cmd_chart_scope() {
  require_admin
  : "${RUN_DIR:?}"
  local chart="${OCE_TRUSTED_CHART:-$RUN_DIR/oce-src/deploy/helm/openclaw-enterprise}"
  [ -d "$chart" ] && [ -s "$RUN_DIR/versions.json" ] || die "run the images stage first ($RUN_DIR)"
  local rendered; rendered=$(mktemp "${TMPDIR:-/tmp}/chart-scope.XXXXXXXX")
  trap 'rm -f "$rendered"' RETURN
  chart_render | bash "$ROOT/scripts/chart-split.sh" outside "$NS" "$P" "$P" > "$rendered"
  [ "$(jq '.items | length' "$rendered")" -gt 0 ] || die "chart render produced no cluster-scoped objects"
  # Refuse unexpected cluster-wide or shared-namespace resources, even from
  # the pinned chart. Never grant permissions rendered by an unreviewed release.
  jq -e --arg p "$P" --arg isn "$(installation_secret_namespace)" '
    all(.items[];
      if .kind == "Namespace" then .metadata.name == $isn
      elif .kind == "ClusterRole" then
        .metadata.name as $name | ($name | startswith($p + "-")) and
        (["openclaw-namespace-observer","openclaw-namespace-worker","openclaw-tenant-worker",
          "openclaw-tenant-api","openclaw-tenant-configuration","openclaw-gateway-observer"] | index($name | ltrimstr($p + "-"))) != null
      elif .kind == "ClusterRoleBinding" then
        .metadata.name as $name | ($name | startswith($p + "-")) and
        (["openclaw-worker-namespaces","openclaw-api-namespaces"] | index($name | ltrimstr($p + "-"))) != null
      elif .kind == "NetworkPolicy" then
        .metadata.namespace == "envoy-gateway-system" and (.metadata.name | test("^" + $p + "-[0-9a-f]{12}-envoy-dataplane$"))
      elif .kind == "Role" or .kind == "RoleBinding" then
        .metadata.namespace == $isn and (.metadata.name == "occ-api-installation-secrets" or .metadata.name == "occ-worker-installation-secrets")
      else false end)' "$rendered" >/dev/null || die "chart contains unexpected privileged objects"
  # Apart from the namespace this run just prepared, pre-existing objects
  # need human reconciliation; never force-adopt another installation's RBAC.
  local object_kind object_name object_ns existing
  while IFS=$'\t' read -r object_kind object_name object_ns; do
    [ "$object_kind" != Namespace ] || continue
    if [ "$object_ns" = - ]; then
      existing=$(k get "$object_kind" "$object_name" --ignore-not-found -o name) || die "could not inspect $object_kind"
    else
      existing=$(k -n "$object_ns" get "$object_kind" "$object_name" --ignore-not-found -o name) || die "could not inspect $object_kind"
    fi
    [ -z "$existing" ] || die "chart object already exists; reconcile before running"
  done < <(jq -r '.items[] | [.kind,.metadata.name,(.metadata.namespace // "-")] | @tsv' "$rendered")
  apply < "$rendered"
  say "chart cluster-scoped objects ready: $(jq '.items | length' "$rendered") objects"
}

# Render the chart with the same values template install-oce.sh uses. Only the
# release name and namespace shape the cluster-scoped objects; other inputs are placeholders.
chart_render() {
  local src="$RUN_DIR/oce-src" d controller chart
  chart=${OCE_TRUSTED_CHART:-$src/deploy/helm/openclaw-enterprise}
  d=$(mktemp -d "${TMPDIR:-/tmp}/chart-values.XXXXXXXX")
  controller=$(jq -er .oce.controller "$RUN_DIR/versions.json")
  sed "s/oce-system/$NS/g" "${OCE_TRUSTED_HELPERS_DIR:-$src/docs/snippets/openshell-quickstart}/kubernetes/values.jq" > "$d/values.jq"
  jq -n --arg cluster oce-test --arg controller "$controller" --arg email chart-scope@example.com \
    --arg hostname chart-scope.example.com --argjson databaseCidrs '["10.0.0.1/32"]' --argjson apiCidrs '["10.0.0.2/32"]' \
    -f "$d/values.jq" > "$d/values.json"
  helm template "$P" "$chart" --namespace "$NS" -f "$d/values.json" \
    --set-string installation.attemptId=chart-scope || { rm -rf "$d"; return 1; }
  rm -rf "$d"
}

# Revocation precedes any privileged uninstall; an uncertain result blocks it.
revoke_installer() {
  local remaining
  k -n "$NS" delete serviceaccount "$SA" --ignore-not-found --wait=true >/dev/null
  remaining=$(k -n "$NS" get serviceaccount "$SA" --ignore-not-found -o name) || die "could not verify installer revocation"
  [ -z "$remaining" ] || die "installer service account still exists"
}

cmd_revoke() { require_admin; revoke_installer; }

cmd_cleanup() {
  require_admin
  say "deleting the installer identity and chart-scope objects of $P"
  # The ServiceAccount first: its tokens stop working at once.
  revoke_installer
  k delete clusterrolebinding,clusterrole -l "oce-test-install=$P" --ignore-not-found >/dev/null
  local n
  for n in default openshift-dns openshift-ingress envoy-gateway-system; do
    k -n "$n" delete rolebinding,role -l "oce-test-install=$P" --ignore-not-found >/dev/null
  done
  k -n envoy-gateway-system delete networkpolicy -l "oce-test-install=$P" --ignore-not-found >/dev/null
  k delete namespace -l "oce-test-install=$P" --ignore-not-found --wait=false >/dev/null
}

case "${1:-}" in
  render) shift; render_rbac ;;
  prepare) shift; cmd_prepare; [ -z "${TOKEN_FILE:-}" ] || cmd_token "$TOKEN_FILE" ;;
  guard-ready) shift; cmd_guard_ready ;;
  watch-envoy) shift; cmd_watch_envoy ;;
  chart-scope) shift; cmd_chart_scope ;;
  token) shift; cmd_token "$@" ;;
  verify) shift; cmd_verify "$@" ;;
  revoke) shift; cmd_revoke ;;
  cleanup) shift; cmd_cleanup ;;
  *) echo "usage: $0 render|prepare|guard-ready|watch-envoy|chart-scope|token FILE|verify FILE|revoke|cleanup" >&2; exit 2 ;;
esac
