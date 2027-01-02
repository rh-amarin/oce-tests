#!/usr/bin/env bash
# Sourced by install-oce.sh in sandbox mode, after OCE's operator-session helpers.
# The sandbox's Kubernetes identity cannot read Secrets, so the two steps that
# do (OCE's `occ installation install` and its `upgrade_installation` helper)
# are done without a Secret read. Everything else is OCE's own helper.

# Flags every sandbox Helm call needs. Helm 4 applies manifests server-side by
# default, which patches adopted objects even when nothing changed; the sandbox
# may only read those. Helm 3 has no such flag and no such behavior.
sandbox_helm_flags() {
  case "$(helm version --template '{{.Version}}' 2>/dev/null)" in
    v4.*) printf '%s\n' --server-side=false ;;
  esac
}

# Install the chart once. This replaces `occ installation install`, which refuses
# any Helm release store but Secrets and reads Secrets to check for earlier
# attempts. The bootstrap credentials follow the same layout occ writes
# (internal/bootstrapcredentials in the OCE source), so later steps find them
# where they expect.
sandbox_helm_install() {
  local attempt cred secret pwkey keykey key flags=()
  while IFS= read -r f; do [ -z "$f" ] || flags+=("$f"); done < <(sandbox_helm_flags)
  attempt=$(openssl rand -hex 32)
  cred="$RUN_DIR/installation-credentials/$attempt"
  mkdir -p -m 700 "$RUN_DIR/installation-credentials" "$cred"
  key="occ_$(openssl rand 32 | base64 | tr '+/' '-_' | tr -d '=\n')"
  printf '%s' "$(openssl rand -hex 16)" > "$cred/initial-admin-password"
  printf '%s' "$key" > "$cred/initial-admin-service-key"
  jq -nc --arg key "$key" '{data:{key:$key}}' > "$cred/bootstrap-client-key.json"
  secret=$(jq -er .bootstrap.credentials.secretName "$RUN_DIR/values.json")
  pwkey=$(jq -er .bootstrap.credentials.passwordKey "$RUN_DIR/values.json")
  keykey=$(jq -er .bootstrap.credentials.serviceKeyKey "$RUN_DIR/values.json")
  mkdir -p -m 700 "$RUN_DIR/install-receipt"
  printf '{"attempt":"%s","driver":"configmap"}\n' "$attempt" > "$RUN_DIR/install-receipt/sandbox-install.json"
  # create (never replace): the chart's initialization hook requires a fresh installation.
  install_phase bootstrap-secret
  k -n "$NS" create secret generic "$secret" --from-file="$pwkey=$cred/initial-admin-password" \
    --from-file="$keykey=$cred/initial-admin-service-key" >/dev/null
  install_phase helm-install
  helm --kubeconfig "$KUBECONFIG" --kube-context "$(k config current-context)" -n "$NS" install "$RELEASE" \
    "$RUN_DIR/oce-src/deploy/helm/openclaw-enterprise" --values "$RUN_DIR/values.json" \
    --set-string "installation.attemptId=$attempt" ${flags[@]+"${flags[@]}"} --wait --timeout 10m
  printf '%s/\n' "$cred" > "$RUN_DIR/credentials-dir"
}

# OCE's upgrade_installation, minus its read of the Installation Secret (its uid,
# resourceVersion and annotation checks). The Secret is patched without that
# optimistic lock: this installer is its only writer.
upgrade_installation() {
  local evidence secret key installation checksum pod ip flags=()
  while IFS= read -r f; do [ -z "$f" ] || flags+=("$f"); done < <(sandbox_helm_flags)
  evidence=$(mktemp -d "$RUN_DIR/installation-upgrade.XXXXXXXX") || return 1
  printf 'Installation change evidence: %s\n' "$evidence"
  helm --kubeconfig "$KUBECONFIG" --kube-context "$CONTEXT" -n "$PLATFORM_NS" \
    status "$RELEASE" -o json > "$evidence/helm-before.json" || return 1
  jq -e '.info.status == "deployed" and (.version | numbers | . > 0)' "$evidence/helm-before.json" >/dev/null || {
    printf 'Resolve the current Helm release before changing its Installation.\n' >&2; return 1; }
  helm --kubeconfig "$KUBECONFIG" --kube-context "$CONTEXT" -n "$PLATFORM_NS" \
    get values "$RELEASE" --all -o json > "$evidence/live-values.json" || return 1
  secret=$(jq -er '.installation.secretName | strings | select(length>0)' "$evidence/live-values.json") || return 1
  key=$(jq -er '.installation.key | strings | select(length>0)' "$evidence/live-values.json") || return 1
  jq -e --arg secret "$secret" --arg key "$key" '
    (.installation.secretName // "occ-installation-startup") == $secret and
    (.installation.key // "installation.yaml") == $key' "$VALUES_FILE" >/dev/null || {
    printf 'Saved values do not match the installed Installation Secret binding.\n' >&2; return 1; }
  read -r pod ip < <(api_pod) || return 1
  kube -n "$PLATFORM_NS" get pod "$pod" -o json > "$evidence/api-pod.json" || return 1
  jq -e --arg secret "$secret" --arg key "$key" '
    any(.spec.volumes[]?; .name == "installation-startup" and .secret.secretName == $secret and
      any(.secret.items[]?; .key == $key and .path == "installation.yaml")) and
    any(.spec.containers[]?; .name == "api" and
      any(.env[]?; .name == "OCC_CONFIG_PATH" and .value == "/etc/openclaw/installation/installation.yaml") and
      any(.volumeMounts[]?; .name == "installation-startup" and .mountPath == "/etc/openclaw/installation"))' \
    "$evidence/api-pod.json" >/dev/null || {
    printf 'Running API does not use the selected Installation Secret binding.\n' >&2; return 1; }
  installation=$(_request_at_pod "$pod" "$ip" body GET /installation | jq -er '.data.id | strings | select(length>0)') || return 1
  cp "$INSTALLATION_FILE" "$evidence/installation.yaml" || return 1
  checksum=$(sha256sum "$evidence/installation.yaml" | cut -d ' ' -f 1) || return 1
  jq --arg checksum "$checksum" '.controlPlane.installationChecksum=$checksum' "$VALUES_FILE" > "$evidence/values.json" || return 1
  # kubectl patch reads the object first, which needs "get" on Secrets. Server-side
  # apply sends the write straight away, so the installer needs no read right.
  jq -n --arg installation "$installation" --arg key "$key" --arg secret "$secret" --arg ns "$PLATFORM_NS" \
    --rawfile document "$evidence/installation.yaml" '
    {apiVersion: "v1", kind: "Secret", metadata: {name: $secret, namespace: $ns,
       annotations: {"openclaw.dev/installation-id": $installation}},
     data: {($key): ($document | @base64)}}' > "$evidence/patch.json" || return 1
  helm --kubeconfig "$KUBECONFIG" --kube-context "$CONTEXT" -n "$PLATFORM_NS" \
    status "$RELEASE" -o json > "$evidence/helm-current.json" || return 1
  jq -e --slurpfile before "$evidence/helm-before.json" '.info.status == "deployed" and .version == $before[0].version' \
    "$evidence/helm-current.json" >/dev/null || {
    printf 'Helm changed during preparation; no Installation patch was submitted.\n' >&2; return 1; }
  # -o name: the response would echo the Secret's data.
  kube -n "$PLATFORM_NS" apply --server-side --force-conflicts --field-manager=oce-sandbox-installer \
    -f "$evidence/patch.json" -o name >/dev/null || return 1
  helm --kubeconfig "$KUBECONFIG" --kube-context "$CONTEXT" -n "$PLATFORM_NS" \
    upgrade "$RELEASE" "$OCE_CHART" -f "$evidence/values.json" ${flags[@]+"${flags[@]}"} --wait || {
    printf 'Installation Secret was patched; inspect the saved evidence before recovery or retry.\n' >&2; return 1; }
  cp "$evidence/values.json" "$VALUES_FILE" || return 1
  kube -n "$PLATFORM_NS" rollout status deployment/openclaw-enterprise-api || return 1
  kube -n "$PLATFORM_NS" rollout status deployment/openclaw-enterprise-worker
}
