#!/usr/bin/env bash
# Post-script of the oce-install harness. Runs on the trusted runner after the
# sandbox exits, only when the result passed the schema check.
# It copies the validated result to $OCE_INSTALL_OUTPUT and splits the proposed
# patch out of it:
#   $OCE_INSTALL_OUTPUT         the result without the patch; patch_state says
#                               none, guarded or rejected
#   <same dir>/proposed.patch   the patch, only when it passed
#                               scripts/guard-patch.sh
# The result is untrusted model output. The patch is never applied or run here:
# the pull request step applies it to a branch after the install is deleted.
set -euo pipefail
umask 077
: "${OCE_INSTALL_OUTPUT:?}" "${FULLSEND_VALIDATED_ITERATION_DIR:?}"
src=$FULLSEND_VALIDATED_ITERATION_DIR/agent-result.json
[ -f "$src" ] || src=$FULLSEND_VALIDATED_ITERATION_DIR/output/agent-result.json
[ -s "$src" ] || { echo 'missing validated result' >&2; exit 1; }
root=${OCE_REPO_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}
out_dir=$(dirname "$OCE_INSTALL_OUTPUT")
patch_file=$out_dir/proposed.patch
rm -f "$patch_file"
state=none
if jq -e '(.result == "FAIL") and ((.patch // "") | gsub("[[:space:]]"; "") | length > 0)' "$src" >/dev/null; then
  # jq -r ends the text with a newline, which git apply needs.
  jq -r '.patch' "$src" > "$patch_file.tmp"
  rc=0
  bash "$root/scripts/guard-patch.sh" "$patch_file.tmp" >&2 || rc=$?
  if [ "$rc" = 0 ]; then mv "$patch_file.tmp" "$patch_file"; state=guarded
  else rm -f "$patch_file.tmp"; state=rejected; fi
fi
# A result with no patch field is saved as it is.
if jq -e 'has("patch")' "$src" >/dev/null; then
  jq --arg state "$state" 'del(.patch) + {patch_state: $state}' "$src" > "$OCE_INSTALL_OUTPUT.tmp"
else
  cp "$src" "$OCE_INSTALL_OUTPUT.tmp"
fi
install -m 600 "$OCE_INSTALL_OUTPUT.tmp" "$OCE_INSTALL_OUTPUT"
rm -f "$OCE_INSTALL_OUTPUT.tmp"
echo "post-oce-install: result=$(jq -r .result "$src") cause=$(jq -r '.cause // "none"' "$src") patch=$state"
