#!/usr/bin/env bash
# Post-script of the oce-fixer harness. Runs on the trusted runner after the
# sandbox exits, only when the result passed the schema check.
# It splits the validated agent result into the two files the controller reads:
#   $OCE_FIX_DIR/out/result.json   cause, summary, fix, fresh (no patch)
#   $OCE_FIX_DIR/out/patch.diff    the agent's unified diff (may be empty)
# The result is untrusted model output: the controller still guards the patch
# (scripts/guard-patch.sh) before it applies anything.
set -euo pipefail
umask 077
: "${OCE_FIX_DIR:?OCE_FIX_DIR must be set}"
: "${FULLSEND_VALIDATED_ITERATION_DIR:?no validated result}"
# fullsend v0.55 points FULLSEND_VALIDATED_ITERATION_DIR at the iteration's
# output directory; accept the iteration directory too.
src=$FULLSEND_VALIDATED_ITERATION_DIR/agent-result.json
[ -f "$src" ] || src=$FULLSEND_VALIDATED_ITERATION_DIR/output/agent-result.json
[ -f "$src" ] || { echo "post-oce-fixer: agent-result.json not found under $FULLSEND_VALIDATED_ITERATION_DIR" >&2; exit 1; }
mkdir -p "$OCE_FIX_DIR/out"
# jq -r ends the text with a newline, which git apply needs.
jq -r '.patch // ""' "$src" > "$OCE_FIX_DIR/out/patch.diff"
[ -n "$(tr -d '[:space:]' < "$OCE_FIX_DIR/out/patch.diff")" ] || : > "$OCE_FIX_DIR/out/patch.diff"
jq '{cause, summary, fix, fresh: (.fresh // false)}' "$src" > "$OCE_FIX_DIR/out/result.json"
echo "post-oce-fixer: cause=$(jq -r .cause "$src"), patch $(wc -l < "$OCE_FIX_DIR/out/patch.diff" | tr -d ' ') lines"
