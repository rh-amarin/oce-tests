#!/usr/bin/env bash
# Fixer, option C of the plan (docs/plan-fullsend-agent.md, C6): Claude Code in
# headless mode with file tools only (no shell, no web). It gets the redacted
# fixer input, edits a copy of the scripts and the knowledge files, and writes
# out/result.json. This script turns its edits into out/patch.diff.
#
# Usage: fixer-claude.sh FIX_DIR    (called by run-oce-test.sh as OCE_FIXER_CMD)
# Model access: ANTHROPIC_API_KEY, or CLAUDE_CODE_USE_VERTEX=1 with Vertex variables.
# No install secret is present here: the controller passes none.
set -euo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=${1:?usage: fixer-claude.sh FIX_DIR}
ws=$D/work
rm -rf "$ws"; cp -R "$D/input/repo" "$ws"
cp "$D/input/log.txt" "$D/input/meta.json" "$ws/"
cp "$D/input/SKILL.md" "$ws/SKILL.md" 2>/dev/null || true
git -C "$ws" init -q && git -C "$ws" add -A &&
  git -C "$ws" -c user.name=fixer -c user.email=fixer@localhost commit -qm base

prompt=$(cat "$ROOT/.fullsend/agents/oce-fixer.md")
( cd "$ws" && claude -p "$prompt" \
    --model "${OCE_FIXER_MODEL:-claude-opus-5-5}" \
    --allowedTools "Read,Edit,Write,Glob,Grep" \
    --disallowedTools "Bash,WebFetch,WebSearch,Task" \
    --permission-mode acceptEdits \
    --max-turns "${OCE_FIXER_MAX_TURNS:-40}" \
    --output-format text ) > "$D/claude.out" 2>&1

[ -s "$ws/result.json" ] || { echo "fixer wrote no result.json" >&2; exit 1; }
mv "$ws/result.json" "$D/out/result.json"
rm -f "$ws/log.txt" "$ws/meta.json" "$ws/SKILL.md"
git -C "$ws" add -A
git -C "$ws" diff --cached --no-color -- install-oce.sh keycloak.sh knowledge > "$D/out/patch.diff"
# Anything the model touched outside the allowlist is dropped and reported.
other=$(git -C "$ws" diff --cached --name-only | grep -vE '^(install-oce\.sh|keycloak\.sh|knowledge/)' || true)
[ -z "$other" ] || echo "ignored edits outside the allowlist: $other" >&2
exit 0
