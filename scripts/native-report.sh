#!/usr/bin/env bash
# Only controller-generated fields, never hostnames, raw logs or model output.
set -euo pipefail
w=$1
state=$w/state.json
revision=$(jq -er '.oce.revision | select(test("^[a-f0-9]{40}$"))' "$w/versions.json" 2>/dev/null || echo unresolved)
version=$(jq -er '.version | select(test("^[A-Za-z0-9._+-]{1,80}$"))' "$w/openshell.json" 2>/dev/null || echo unresolved)
printf '### OpenShell compatibility test for #%s\n\n' "$ISSUE"
jq -r '"**\(.result)** — \(.reason)\n\nAttempts: \(.rounds)/3. Tested commit: `\(if .tested_sha == "" then "unverified" else .tested_sha end)`."' "$state"
if [[ ${OCE_COMMIT:-} =~ ^[0-9a-f]{7,40}$ ]]; then printf '\nRequested OCE commit: `%s`.\n' "$OCE_COMMIT"; fi
printf '\nOCE `%s` (%s), HyperShell OpenShell `%s`.\n' "$revision" "${OCE_CHANNEL:-latest}" "$version"
if [ "${OCE_CUSTOM_BUILD:-no}" = yes ] && [ ! -s "$w/custom-images.json" ]; then
  echo "A custom image build was requested but did not produce both verified images."
fi
if [ -s "$w/custom-images.json" ] && jq -e '.source == "custom" and (.controller | test("^quay[.]io/amarin/oce-tests@sha256:[a-f0-9]{64}$")) and (.runtime | test("^quay[.]io/amarin/oce-tests@sha256:[a-f0-9]{64}$"))' "$w/custom-images.json" >/dev/null; then
  echo "Custom images were built on the test cluster from the requested commit and published to Quay."
  jq -r '"Controller: `\(.controller)`; runtime: `\(.runtime)`."' "$w/custom-images.json"
  echo "Build recipe: pinned CA bundle, HTTPS Debian mirrors and explicit Node heap limit."
fi
if [ -e "$w/trusted-execution" ]; then echo "The trusted OpenShell sandbox started the compatibility loop."
elif [ -s "$w/launch-phase" ]; then
  phase=$(cat "$w/trusted-phase" 2>/dev/null || cat "$w/launch-phase")
  case "$phase" in gateway|stage|create|policy|upload|monitor|startup|evidence|inputs|tools|checkout|cluster|missing-[a-z]*) echo "Trusted sandbox stopped during $phase." ;; esac
fi
if [ -e "$w/direct-model-ready" ]; then echo "OCE verified its direct EnMaaS credential source."; fi
if [ -e "$w/cli-phase" ]; then
  phase=$(cat "$w/cli-phase")
  case "$phase" in inputs|namespace|policy|login|job|waiting|image|cli|client|timeout) echo "Test gateway client stopped at $phase." ;; esac
fi
if [ -s "$w/native-phase" ]; then
  phase=$(cat "$w/native-phase")
  case "$phase" in login|create|name-limit|policy|authorization|image|provider|upload|inference|decision|deletion) echo "Last repair agent phase: $phase." ;; esac
fi
jq -r 'select(.failure_category != null and .failure_category != "") | "Failure category: \(.failure_category)."' "$state"
jq -r 'select(.install_detail? | type == "string" and test("^(unknown|preflight|startup-secret|dns-policy|dns-service|dns-vip-policy|helm-setup|bootstrap-secret|helm-install|api-rollout) (unknown|secret-guard|security-context|kubernetes-rbac|permission-denied|forbidden|unauthorized) (unknown|get|list|watch|create|update|patch|delete) (unknown|secrets|configmaps|pods|deployments|services|serviceaccounts|networkpolicies|roles|rolebindings|clusterroles|clusterrolebindings|securitycontextconstraints|jobs|persistentvolumeclaims|events)$")) | (.install_detail | split(" ")) | "Install diagnostic: phase `\(.[0])`; reason `\(.[1])`; verb `\(.[2])`; resource `\(.[3])`."' "$state"
if [ -s "$w/rounds.tsv" ]; then
  awk -F '\t' '
    FILENAME==ARGV[1] {sha[$1]=$2; next}
    FILENAME==ARGV[2] {failure[$1]=$2; next}
    {printf "\n- Attempt %d · step 02 candidate `%s` · %d s · exit %d", $1, sha[$1], $4, $2
     if ($1 in failure) printf " · step 04 failed (`%s`)", failure[$1]
     else if ($3 != "-") printf " · failed step %s", $3
     printf "\n"}' "$w/candidates.tsv" "$w/verification.tsv" "$w/rounds.tsv"
fi
if [ -e "$w/verification-repaired" ]; then
  echo "Step 04 → 03 → 02. After verified cleanup, the agent edit restored the original installer byte for byte."
fi
if [ -s "$w/challenge.sha256" ] && grep -Eq '^[0-9a-f]{64}$' "$w/challenge.sha256"; then
  printf '\nTrusted OpenShell sandbox verified deployment and exact fresh OCE agent reply. Challenge SHA-256 `%s`.\n' "$(cat "$w/challenge.sha256")"
else
  printf '\nIndependent agent challenge unverified.\n'
fi
if [ -e "$w/native-clean" ]; then echo "Cleanup verified for install, both temporary gateways and any repair relay."
else echo "Cleanup unverified. Automatic merge blocked."; fi
if [ "${OCE_PLANT_BUG:-}" = yes ]; then echo "Validation only. No PR or merge."; fi
printf '\n[Actions run](%s)\n' "$RUN_URL"
if [ -n "${PR_URL:-}" ]; then
  echo "Result PR: $PR_URL"
  if [ -e "$w/merged" ]; then echo "Merged after required checks."
  elif [ -s "$w/merge-stop" ]; then echo "Merge blocked at $(cat "$w/merge-stop")."
  else echo "Automatic merge disabled or prerequisites unmet."; fi
fi
