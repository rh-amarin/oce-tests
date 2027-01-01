#!/bin/sh
# Runs in an opt-in, short-lived build Job. Never print registry credentials.
set -eu
umask 077
: "${SOURCE_SHA:?}" "${ISSUE:?}" "${RUN_ID:?}"
printf '%s' "$SOURCE_SHA" | grep -Eq '^[0-9a-f]{40}$'
printf '%s' "$ISSUE" | grep -Eq '^[0-9]+$'
printf '%s' "$RUN_ID" | grep -Eq '^[0-9]+$'
export HOME=/tmp/builder-home XDG_RUNTIME_DIR=/tmp/builder-run TMPDIR=/tmp DOCKER_CONFIG=/tmp/registry-auth
mkdir -p "$HOME" "$XDG_RUNTIME_DIR" "$DOCKER_CONFIG" /tmp/source
chmod 700 "$XDG_RUNTIME_DIR" "$DOCKER_CONFIG"
username=$(cat /credentials/username)
password=$(cat /credentials/password)
auth=$(printf '%s:%s' "$username" "$password" | base64 | tr -d '\n')
unset username password
printf '{"auths":{"quay.io":{"auth":"%s"}}}\n' "$auth" > "$DOCKER_CONFIG/config.json"
unset auth
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
cd /tmp/source
git init -q
git remote add origin https://github.com/openclaw/openclaw-enterprise.git
git fetch -q --depth=1 origin "$SOURCE_SHA"
git checkout -q --detach FETCH_HEAD
[ "$(git rev-parse HEAD)" = "$SOURCE_SHA" ]
value() { sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$2" | head -1; }
node_base=$(value NODE_BASE_IMAGE scripts/ci/test-suites/images-packaging.json)
openclaw_commit=$(value commit deploy/runtime/openclaw-source.json)
openclaw_sha=$(value sourceArchiveSha256 deploy/runtime/openclaw-source.json)
openclaw_time=$(value buildTimestamp deploy/runtime/openclaw-source.json)
printf '%s' "$node_base" | grep -Eq '^docker\.io/library/node:[a-z0-9.-]+@sha256:[0-9a-f]{64}$'
printf '%s' "$openclaw_commit" | grep -Eq '^[0-9a-f]{40}$'
printf '%s' "$openclaw_sha" | grep -Eq '^[0-9a-f]{64}$'
printf '%s' "$openclaw_time" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
grep -Fxq "ARG NODE_BASE_IMAGE=$node_base" deploy/runtime/Dockerfile
grep -q '^RUN apt-get update --error-on=any' Dockerfile
grep -q '^RUN apt-get update --error-on=any' deploy/runtime/Dockerfile
grep -q '^RUN export OPENCLAW_INTERNAL_DOCKER_BUILD_PLUGIN_IDS' deploy/runtime/Dockerfile
# Cluster egress is HTTPS-only; bootstrap a pinned CA bundle before apt.
sed -i '/^RUN apt-get update --error-on=any/i COPY --from=docker.io/library/alpine:3.21@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt\nRUN sed -i "s@http://deb.debian.org@https://deb.debian.org@g" /etc/apt/sources.list.d/debian.sources' Dockerfile deploy/runtime/Dockerfile
sed -i '/^RUN export OPENCLAW_INTERNAL_DOCKER_BUILD_PLUGIN_IDS/i ENV OPENCLAW_TSDOWN_MAX_OLD_SPACE_MB=4096' deploy/runtime/Dockerfile
epoch=$(git show -s --format=%ct HEAD)
export BUILDKITD_FLAGS='--oci-worker-no-process-sandbox --oci-worker-snapshotter=fuse-overlayfs --oci-max-parallelism=2'
repo=quay.io/amarin/oce-tests
tag="issue-$ISSUE-run-$RUN_ID"
buildctl-daemonless.sh build --frontend dockerfile.v0 --local context=. --local dockerfile=. \
  --opt filename=Dockerfile --opt target=runtime --opt "build-arg:NODE_BASE_IMAGE=$node_base" \
  --opt "build-arg:OCC_BUILD_REVISION=$SOURCE_SHA" --opt "build-arg:SOURCE_DATE_EPOCH=$epoch" \
  --opt "label:org.opencontainers.image.revision=$SOURCE_SHA" \
  --opt label:org.opencontainers.image.source=https://github.com/openclaw/openclaw-enterprise \
  --metadata-file /tmp/controller-metadata.json --output "type=image,name=$repo:$tag-controller,push=true"
buildctl-daemonless.sh build --frontend dockerfile.v0 --local context=. --local dockerfile=. \
  --opt filename=deploy/runtime/Dockerfile --opt "build-arg:NODE_BASE_IMAGE=$node_base" \
  --opt "build-arg:OCC_BUILD_REVISION=$SOURCE_SHA" --opt "build-arg:SOURCE_DATE_EPOCH=$epoch" \
  --opt "build-arg:OPENCLAW_COMMIT=$openclaw_commit" --opt "build-arg:OPENCLAW_SOURCE_SHA256=$openclaw_sha" \
  --opt "build-arg:OPENCLAW_BUILD_TIMESTAMP=$openclaw_time" --opt "label:org.opencontainers.image.revision=$SOURCE_SHA" \
  --opt label:org.opencontainers.image.source=https://github.com/openclaw/openclaw-enterprise \
  --metadata-file /tmp/runtime-metadata.json --output "type=image,name=$repo:$tag-runtime,push=true"
for component in controller runtime; do
  digest=$(value containerimage.digest "/tmp/$component-metadata.json")
  printf '%s' "$digest" | grep -Eq '^sha256:[0-9a-f]{64}$'
  printf 'OCE_BUILD_%s=%s\n' "$(printf '%s' "$component" | tr '[:lower:]' '[:upper:]')" "$digest"
done
