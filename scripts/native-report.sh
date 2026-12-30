#!/usr/bin/env bash
# Only controller-generated fields, never hostnames, raw logs or model output.
set -euo pipefail
w=$1
state=$w/state.json
revision=$(jq -er '.oce.revision | select(test("^[a-f0-9]{40}$"))' "$w/versions.json" 2>/dev/null || echo unresolved)
version=$(jq -er '.version | select(test("^[A-Za-z0-9._+-]{1,80}$"))' "$w/openshell.json" 2>/dev/null || echo unresolved)
printf '### OpenShell compatibility test for #%s\n\n' "$ISSUE"
jq -r '"**\(.result)** — \(.reason)\n\nAttempts: \(.rounds)/3. Tested commit: `\(if .tested_sha == "" then "unverified" else .tested_sha end)`."' "$state"
printf '\nOCE `%s` (%s), HyperShell OpenShell `%s`.\n' "$revision" "${OCE_CHANNEL:-latest}" "$version"
if [ -s "$w/native-phase" ]; then
  phase=$(cat "$w/native-phase")
  case "$phase" in login|create|name-limit|policy|authorization|image|provider|upload|inference|decision|deletion) echo "Last agent phase: $phase." ;; esac
fi
jq -r 'select(.failure_category != null and .failure_category != "") | "Failure category: \(.failure_category)."' "$state"
if [ -s "$w/rounds.tsv" ]; then
  awk -F '\t' '{printf "\n- Attempt %d took %d s, exit %d, failed step %s.\n",$1,$4,$2,$3}' "$w/rounds.tsv"
fi
if [ -s "$w/challenge.sha256" ] && grep -Eq '^[0-9a-f]{64}$' "$w/challenge.sha256"; then
  printf '\nRunner verified deployment and exact fresh OCE agent reply. Challenge SHA-256 `%s`.\n' "$(cat "$w/challenge.sha256")"
else
  printf '\nIndependent agent challenge unverified.\n'
fi
if [ -e "$w/native-clean" ]; then echo "Cleanup verified for install, relay and temporary gateway."
elif [ -e "$w/native-no-install-clean" ]; then echo "Installation never started. Relay and temporary gateway deletion verified."
else echo "Cleanup unverified. Automatic merge blocked."; fi
if [ "${OCE_PLANT_BUG:-}" = yes ]; then echo "Validation only. No PR or merge."; fi
printf '\n[Actions run](%s)\n' "$RUN_URL"
if [ -n "${PR_URL:-}" ]; then
  echo "Result PR: $PR_URL"
  if [ -e "$w/merged" ]; then echo "Merged after required checks."
  elif [ -s "$w/merge-stop" ]; then echo "Merge blocked at $(cat "$w/merge-stop")."
  else echo "Automatic merge disabled or prerequisites unmet."; fi
fi
