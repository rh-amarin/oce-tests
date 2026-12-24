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
V=$W/versions.json
[ -s "$V" ] || V=$W/run-dir/versions.json
STEPS=$W/run-dir/run/steps.tsv
j() { jq -r "$1" "$S" 2>/dev/null || echo "?"; }

{
  if [ -s "$S" ]; then
    echo "## OCE install test: $(j .result)"
    echo
    echo "| | |"
    echo "|---|---|"
    echo "| Result | **$(j .result)** - $(j .reason) |"
    [ "${OCE_PLANT_BUG:-no}" != yes ] || echo "| Planted test bug | yes (tests/fixtures/planted-bug.patch); no learning pull request |"
    echo "| Install prefix | \`$(j .prefix)\` |"
    echo "| Rounds | $(j .rounds) of $(j .max_rounds) |"
    echo "| Time | $(( $(j .seconds) / 60 )) min |"
    [ -z "$(j '.failed_step // empty')" ] || echo "| Last failed step | \`$(j .failed_step)\` |"
    case "$(j '.failure_category // empty')" in permission|missing-resource|template|timeout|network|unknown) echo "| Failure category | \`$(j .failure_category)\` |" ;; esac
  else
    echo "## OCE install test: ERROR"
    echo
    echo "The controller did not finish. No state file was written."
  fi
  if [ -s "$S" ] && jq -e '.failed_step == "agent" and (.agent_diagnostics | type == "object")' "$S" >/dev/null 2>&1; then
    # Treat even a schema-validated agent result as untrusted; allowlist again.
    diag=$(python3 -I "$ROOT/scripts/agent-diagnostics.py" sanitize-result "$S" 2>/dev/null || true)
    if [ -n "$diag" ]; then
      echo
      echo "### Agent failure diagnostics"
      echo
      printf '%s\n' "$diag" | jq -r '"- Installer phase: `\(.phase)`",
        "- Provisioning status / phase / code: `\(.provision_status)` / `\(.provision_phase)` / `\(.provision_code)`",
        "- Last provisioning attempt code: `\(.last_attempt_code)`",
        "- Deployment status / code: `\(.deployment_status)` / `\(.deployment_code)`",
        "- Model probe kind / detail / retried: `\(.probe_kind)` / `\(.probe_detail)` / `\(.probe_retried)`",
        "- Turn status: `\(.turn_status)`",
                "- Helper mode / failure: `\(.helper_mode)` / `\(.helper_reason)`",
        "- Helper termination / exit code: `\(.helper_termination)` / `\(.helper_exit_code)`"'
      echo "- Unknown means no recognized structured evidence was available."
    fi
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
  # OpenShell of the gateway under test, read live by openshell-version.sh.
  if [ -s "$W/openshell.json" ] && [ -n "$(jq -r '.version // empty' "$W/openshell.json")" ]; then
    jq -r '"- OpenShell (gateway under test): `\(.version)` at `\(.gateway_server | sub("^https://"; ""))`"' "$W/openshell.json"
  elif [ -s "$W/openshell.json" ]; then
    echo "- OpenShell (gateway under test): not read ($(jq -r '.error // "unknown"' "$W/openshell.json" | cut -c1-200))"
  else
    echo "- OpenShell (gateway under test): not read"
  fi
  # The hyp0 gateway made for this run; the agent sandboxes run on it.
  TG=${OCE_TEST_GW_DIR:-}
  case "${TG:+hyp0}" in
    hyp0)
      gname=$(cat "$TG/name" 2>/dev/null || echo "?")
      if [ -e "$TG/failed" ]; then
        echo "- Gateway under test: hyp0, new gateway \`$gname\` - **not ready**: $(head -c 300 "$TG/failed")"
      elif [ -e "$TG/ready" ]; then
        echo "- Gateway under test: hyp0, new gateway \`$gname\`, ready after $(cat "$TG/ready") s"
      else
        echo "- Gateway under test: hyp0, new gateway \`$gname\` (did not finish setting up)"
      fi ;;
  esac
  if [ -s "$STEPS" ]; then
    echo
    echo "### Steps"
    echo
    echo "| Step | Result | Seconds |"
    echo "|------|--------|---------|"
    awk -F'\t' '{printf "| %s | %s | %s |\n", $1, $2, $3}' "$STEPS"
  fi
  # Parts of the agent step (the slowest step), from its last attempt.
  PARTS=$W/run-dir/run/agent-parts.tsv
  if [ -s "$PARTS" ]; then
    echo
    echo "Parts of the \`agent\` step (last attempt):"
    echo
    echo "| Part | Seconds |"
    echo "|------|---------|"
    awk -F'\t' '{printf "| %s | %s |\n", $1, $2}' "$PARTS"
  fi
  if [ -s "$W/fixes.jsonl" ]; then
    echo
    echo "### Fixes tried by the agent"
    echo
    jq -r '"- Round \(.round): \(if .applied then "applied" elif .rejected then "REJECTED by the patch guard" else "not applied" end) (cause: \(.cause)). \(.summary) Fix: \(.fix)"' "$W/fixes.jsonl" | cut -c1-600
  fi
  if [ -s "$W/fixer-runs.jsonl" ] || [ -s "${OCE_GW_DIR:-/nonexistent}/name" ]; then
    echo
    echo "### Fixer agent runs"
    echo
    if [ -s "${OCE_GW_DIR:-/nonexistent}/name" ]; then
      gwn=$(head -n1 "$OCE_GW_DIR/name")
      if [ -s "$OCE_GW_DIR/ready" ]; then
        echo "Fullsend gateway \`$gwn\` on hyp0 was ready and is retained for reuse."
      else
        echo "Fullsend gateway \`$gwn\` on hyp0 did not become ready: $(head -c 200 "$OCE_GW_DIR/failed" 2>/dev/null || echo unknown)."
      fi
      echo
    fi
    if [ -s "$W/fixer-runs.jsonl" ]; then
      echo "| Round | Model | Effort | Agent time | Whole call | Cost | Result check | Outcome |"
      echo "|-------|-------|--------|------------|------------|------|--------------|---------|"
      while IFS= read -r line; do
        r=$(jq -r .round <<<"$line")
        outcome=$(jq -r --argjson r "$r" 'select(.round==$r) | if .applied then "patch applied" elif .rejected then "patch rejected by the guard" else "no patch (cause: \(.cause))" end' "$W/fixes.jsonl" 2>/dev/null | head -n1)
        [ -n "$outcome" ] || outcome="fixer stopped (see below)"
        jq -r --arg o "$outcome" '"| \(.round) | \(.model // "-") | \(.effort // "-") | \(.agent_time // "-") | \(.seconds)s | \(.cost // "-") | \(.validation // "-") | \($o) |"' <<<"$line"
      done < "$W/fixer-runs.jsonl"
      echo
      echo "The fixer ran with fullsend $(jq -r '.fullsend // "?"' "$W/fixer-runs.jsonl" | head -n1 | cut -c1-60) in an OpenShell sandbox. It got the redacted log only, no install secret."
      if [ "$(jq -s 'map(.sanitized|tonumber? // 0)|add' "$W/fixer-runs.jsonl")" != 0 ]; then
        echo "fullsend sanitized parts of the agent output before it left the sandbox."
      fi
      echo "Trace IDs: $(jq -r '.trace_id // empty' "$W/fixer-runs.jsonl" | paste -sd' ' -)"
    fi
  fi
  if [ -s "$W/fixer-error.json" ]; then
    F=$W/fixer-error.json
    echo
    echo "### No validated fixer result"
    echo
    echo "Round $(jq -r .round "$F") failed, so the controller called the fixer to repair the script."
    echo "The fixer did not return a validated result. Nothing in the installer was changed."
    echo
    case $(jq -r .stage "$F") in
      gateway) echo "- What broke: the throwaway hyp0 fullsend gateway was not ready."
               echo "- Usual causes: hyp0 refused the sign-in of the \`oce-fixer\` account, or the gateway did not start in time."
               echo "- Where to look: the step "Delete the fullsend gateway" in the run log prints the gateway setup log." ;;
      sandbox) echo "- What broke: \`fullsend run oce-fixer\` failed before the agent gave an answer."
               echo "- Usual causes: the sandbox did not start on the gateway, or the model (Vertex) was not reachable."
               echo "- Where to look: the step "Install with retries" in the run log." ;;
      result)  echo "- What broke: the agent ran, but its answer did not have the required shape, so it was thrown away." ;;
      timeout) echo "- What broke: the fixer did not finish within its time limit." ;;
      *)       echo "- What broke: the fixer stopped with an error the controller does not know." ;;
    esac
    echo "- Detail: \`$(jq -r .reason "$F" | tr '\n`' '  ' | cut -c1-300)\`"
    echo "- Next: fix the fixer setup, then re-run (remove and add the \`agent/oce-test\` label)."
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
  if [ -s "$W/proposed-url" ]; then
    echo "### Unverified proposed fix"
    echo "$(cat "$W/proposed-url")"
    echo
  fi
  echo "### Cleanup"
  if [ -s "$W/relay.json" ]; then
    jq -r 'select((.namespace | test("^oce-relay-[0-9a-f]{16}$")) and (.uid | test("^[A-Za-z0-9-]{10,64}$"))) | "- Relay cleanup is uncertain: namespace `\(.namespace)`, UID `\(.uid)`. Reconcile by UID."' "$W/relay.json"
  fi
  if [ -s "$W/cleanup.json" ]; then
    if jq -e .kept "$W/cleanup.json" >/dev/null; then
      echo "- **Install \`$(jq -r .prefix "$W/cleanup.json")\` kept on oce-test**, as the issue asked."
      host=$(jq -r '.host // empty' "$W/run-dir/console.json" 2>/dev/null || true)
      [ -z "$host" ] || echo "- Console: https://$host/ (sign in with SSO)"
      [ -z "${OCE_TEST_GW_DIR:-}" ] || echo "- Its hyp0 gateway \`$(cat "${OCE_TEST_GW_DIR:-}/name" 2>/dev/null)\` is kept with it."
      echo "- To delete it: remove the label \`agent/keep-install\`. The nightly sweep then deletes it. A new run on this issue also deletes it first."
    elif jq -e .gone "$W/cleanup.json" >/dev/null; then
      echo "- Install \`$(jq -r .prefix "$W/cleanup.json")\` deleted."
      if [ -s "${OCE_TEST_GW_DIR:-}/name" ]; then
        if [ -e "$OCE_TEST_GW_DIR/deleted" ]; then echo "- Deletion was requested for hyp0 gateway \`$(cat "$OCE_TEST_GW_DIR/name")\`; infrastructure reconciliation may continue."
        else echo "- **hyp0 gateway \`$(cat "$OCE_TEST_GW_DIR/name")\` may be left over.** The nightly sweep will retry."; fi
      fi
    elif jq -e '.reason == "install ownership was not established"' "$W/cleanup.json" >/dev/null; then
      echo "- This run did not establish ownership of an install; no install was deleted."
    else
      echo "- **Cleanup is uncertain:** inspect this run's owned resources before retrying."
    fi
  else
    echo "- Cleanup did not run."
  fi
  if [ -s "$S" ] && [ -n "$(j '.tested_sha // empty')" ]; then
    echo "Tested installer commit: \`$(j .tested_sha)\`"
  fi
  [ -z "$PR_URL" ] || { echo; echo "Result pull request: $PR_URL"; }
  [ -z "$RUN_URL" ] || { echo; echo "Run: $RUN_URL"; }
} | python3 -I "$ROOT/scripts/redact.py"
