#!/bin/sh
# Provide only independently inspected custom-image metadata to the installer.
set -eu
if [ "$#" = 7 ] && [ "$1" = inspect ] && [ "$2" = --override-os ] && [ "$3" = linux ] &&
   [ "$4" = --override-arch ] && [ "$5" = amd64 ] && [ "$6" = --no-tags ]; then
  : "${OCE_CUSTOM_INSPECT_DIR:?}" "${OCE_COMMIT:?}"
  for component in controller runtime; do
    expected=$(jq -er --arg key "$component" --arg revision "$OCE_COMMIT" 'select(.source == "custom" and .revision == $revision) | .[$key] | select(test("^quay[.]io/amarin/oce-tests@sha256:[a-f0-9]{64}$"))' "$OCE_CUSTOM_INSPECT_DIR/custom-images.json")
    if [ "$7" = "docker://$expected" ]; then
      file="$OCE_CUSTOM_INSPECT_DIR/custom-$component.inspect.json"
      [ -f "$file" ] && [ ! -L "$file" ] && [ "$(wc -c < "$file")" -lt 4096 ]
      digest=${expected##*@}
      jq -e --arg digest "$digest" --arg revision "$OCE_COMMIT" \
        '.Digest == $digest and .Labels["org.opencontainers.image.revision"] == $revision' "$file" >/dev/null
      cat "$file"
      exit 0
    fi
  done
  case "$7" in docker://quay.io/amarin/oce-tests@*) exit 1;; esac
fi
exec /usr/bin/skopeo "$@"
