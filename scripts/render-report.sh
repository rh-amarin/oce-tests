#!/usr/bin/env bash
# Build the issue comment from the controller's files. Output is redacted.
# Usage: render-report.sh WORK_DIR [RUN_URL] [PR_URL]  -> markdown on stdout
# The text comes from a fixed template and the run's files; no model writes it.
set -euo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")/.." && pwd)
W=${1:?usage: render-report.sh WORK_DIR [RUN_URL] [PR_URL]}
RUN_URL=${2:-}
PR_URL=${3:-}
S=$W/state.json
V=$W/run-dir/versions.json
STEPS=$W/run-dir/run/steps.tsv
j() { jq -r "$1" "$S" 2>/dev/null || echo "?"; }

{
  if [ -s "$S" ]; then
    echo "## OCE install test: $(j .result)"
    echo
    echo "| | |"
    echo "|---|---|"
    echo "| Result | **$(j .result)** - $(j .reason) |"
    echo "| Install prefix | \`$(j .prefix)\` |"
    echo "| Rounds | $(j .rounds) of $(j .max_rounds) |"
    echo "| Time | $(( $(j .seconds) / 60 )) min of $(( $(j .deadline_seconds) / 60 )) min |"
    [ -z "$(j '.failed_step // empty')" ] || echo "| Last failed step | \`$(j .failed_step)\` |"
  else
    echo "## OCE install test: ERROR"
    echo
    echo "The controller did not finish. No state file was written."
  fi
  echo
  echo "### Versions"
  if [ -s "$V" ]; then
    jq -r '"- OCE channel: `\(.oce.channel)`, revision `\(.oce.revision)`",
           "- Controller image: `\(.oce.controller)`",
           "- Runtime image: `\(.oce.runtime)`",
           "- Image created: \(.oce.image_created)",
           "- Envoy: \(if .envoy then "`\(.envoy)`" else "OCE default" end)"' "$V"
  else
    echo "- Not resolved (the run stopped before the images step finished)."
  fi
  if [ -s "$STEPS" ]; then
    echo
    echo "### Steps"
    echo
    echo "| Step | Result | Seconds |"
    echo "|------|--------|---------|"
    awk -F'\t' '{printf "| %s | %s | %s |\n", $1, $2, $3}' "$STEPS"
  fi
  if [ -s "$W/fixes.jsonl" ]; then
    echo
    echo "### Fixes tried by the agent"
    echo
    jq -r '"- Round \(.round): \(if .applied then "applied" elif .rejected then "REJECTED by the patch guard" else "not applied" end) (cause: \(.cause)). \(.summary) Fix: \(.fix)"' "$W/fixes.jsonl" | cut -c1-600
    [ -z "$PR_URL" ] || { echo; echo "Learning pull request: $PR_URL"; }
  fi
  if [ -s "$S" ] && [ "$(j .result)" != PASS ] && [ -n "$(j '.failed_step // empty')" ]; then
    log=$(awk -F'\t' -v s="$(j .failed_step)" '$1==s{l=$4} END{print l}' "$STEPS" 2>/dev/null || true)
    if [ -n "$log" ] && [ -f "$log" ]; then
      echo
      echo "### Last lines of the failed step"
      echo
      echo '```text'
      tail -n 25 "$log" | cut -c1-300
      echo '```'
    fi
  fi
  echo
  echo "### Cleanup"
  if [ -s "$W/cleanup.json" ]; then
    if jq -e .gone "$W/cleanup.json" >/dev/null; then
      echo "- Install \`$(jq -r .prefix "$W/cleanup.json")\` deleted."
    else
      echo "- **LEFTOVER: \`$(jq -r .prefix "$W/cleanup.json")\` is still on oce-test.** The nightly sweep will retry."
    fi
  else
    echo "- Cleanup did not run."
  fi
  [ -z "$RUN_URL" ] || { echo; echo "Run: $RUN_URL"; }
} | python3 -I "$ROOT/scripts/redact.py"
