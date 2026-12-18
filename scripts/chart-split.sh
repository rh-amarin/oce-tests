#!/usr/bin/env bash
# Split `helm template` output (stdin) into the objects a namespaced installer
# can create and the rest. Prints a JSON List on stdout.
#   chart-split.sh outside NAMESPACE RELEASE PREFIX   cluster-scoped objects and objects in other
#                                                      namespaces, labelled and annotated so Helm
#                                                      adopts them and cleanup finds them
#   chart-split.sh inside NAMESPACE                    everything else
# Needs yq and jq. Works on macOS bash 3.2.
set -euo pipefail
mode=${1:?usage: chart-split.sh outside NAMESPACE RELEASE PREFIX | inside NAMESPACE}
ns=${2:?namespace}
CLUSTER_KINDS='["Namespace","ClusterRole","ClusterRoleBinding","CustomResourceDefinition","PersistentVolume","StorageClass","PriorityClass","APIService","ValidatingWebhookConfiguration","MutatingWebhookConfiguration","ValidatingAdmissionPolicy","ValidatingAdmissionPolicyBinding","IngressClass","RuntimeClass","GatewayClass"]'
case "$mode" in
  outside)
    rel=${3:?release}; prefix=${4:?prefix}
    yq -o=json -I=0 '.' | jq -s --arg ns "$ns" --arg rel "$rel" --arg prefix "$prefix" --argjson cluster "$CLUSTER_KINDS" '
      map(select(. != null))
      | map(select((.kind as $k | $cluster | index($k)) or ((.metadata.namespace // $ns) != $ns)))
      | map(.metadata.labels = ((.metadata.labels // {}) + {"app.kubernetes.io/managed-by":"Helm","oce-test-install":$prefix})
            | .metadata.annotations = ((.metadata.annotations // {}) + {"meta.helm.sh/release-name":$rel,"meta.helm.sh/release-namespace":$ns}))
      | {apiVersion:"v1",kind:"List",items:.}' ;;
  inside)
    yq -o=json -I=0 '.' | jq -s --arg ns "$ns" --argjson cluster "$CLUSTER_KINDS" '
      map(select(. != null))
      | map(select(((.kind as $k | $cluster | index($k)) or ((.metadata.namespace // $ns) != $ns)) | not))
      | {apiVersion:"v1",kind:"List",items:.}' ;;
  *) echo "usage: chart-split.sh outside|inside ..." >&2; exit 2 ;;
esac
