#!/bin/sh
# Cluster-side public Quay inspection. No registry or Kubernetes credentials.
set -eu
umask 077
export HOME=/tmp/oce-inspect-home
mkdir -p "$HOME"
for component in CONTROLLER RUNTIME; do
  case "$component" in CONTROLLER) image=$CONTROLLER_IMAGE;; RUNTIME) image=$RUNTIME_IMAGE;; esac
  printf '%s' "$image" | grep -Eq '^quay[.]io/amarin/oce-tests@sha256:[0-9a-f]{64}$'
  skopeo inspect --override-os linux --override-arch amd64 --no-tags "docker://$image" > "/tmp/$component.json"
  jq -c '{Digest,Created,Labels:{"org.opencontainers.image.revision":.Labels["org.opencontainers.image.revision"]}}' "/tmp/$component.json" > "/tmp/$component.public.json"
  printf 'OCE_INSPECT_%s=' "$component"
  base64 < "/tmp/$component.public.json" | tr -d '\n'
  printf '\n'
done
