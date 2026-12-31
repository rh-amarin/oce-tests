#!/usr/bin/env bash
# One status comment per run on the issue, edited in place while the run goes.
# The comment is found by a hidden marker with the run id, so the gate job and
# the run job (separate machines) edit the same comment.
#
#   status-comment.sh set TEXT     create or replace the status text
#   status-comment.sh watch        update it every OCE_STATUS_INTERVAL seconds
#                                  (default 60) from WORK_DIR, until killed
#
# Env: GH_TOKEN (issues: write), REPOSITORY, ISSUE, GITHUB_RUN_ID, RUN_URL;
#      watch also reads WORK_DIR and OCE_GW_DIR.
# Text goes through scripts/redact.py. Failures never fail the run.
set -uo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${REPOSITORY:?}" "${ISSUE:?}" "${GITHUB_RUN_ID:?}"
marker="<!-- oce-test-status run=$GITHUB_RUN_ID -->"

comment_id() {
  gh api "repos/$REPOSITORY/issues/$ISSUE/comments?per_page=100" --paginate \
    --jq ".[] | select(.body | startswith(\"$marker\")) | .id" 2>/dev/null | tail -n1
}

set_text() { # set_text TEXT
  local body id
  body=$(printf '%s\n%s\n\n[Run %s](%s)\n' "$marker" "$1" "$GITHUB_RUN_ID" "${RUN_URL:-}" | python3 -I "$ROOT/scripts/redact.py")
  id=$(comment_id)
  if [ -n "$id" ]; then
    gh api -X PATCH "repos/$REPOSITORY/issues/comments/$id" -f body="$body" >/dev/null 2>&1 ||
      echo "status-comment: could not edit comment $id" >&2
  else
    gh api -X POST "repos/$REPOSITORY/issues/$ISSUE/comments" -f body="$body" >/dev/null 2>&1 ||
      echo "status-comment: could not post the status comment" >&2
  fi
}

progress() { # progress START_EPOCH -> status text from the controller's files
  local w=${WORK_DIR:?} steps=$WORK_DIR/run-dir/run/steps.tsv min round last passed text gw phase subphase
  min=$(( ($(date +%s) - $1) / 60 ))
  round=$(( $(wc -l < "$w/rounds.tsv" 2>/dev/null || echo 0) ))
  passed=$(awk -F'\t' '$2=="pass"' "$steps" 2>/dev/null | wc -l | tr -d ' ')
  last=$(tail -n1 "$steps" 2>/dev/null | cut -f1,2 | tr '\t' ' ')
  text="**OCE install test: running** - $min min elapsed"
  text="$text"$'\n\n'"- Attempts completed: $round of ${OCE_MAX_ROUNDS:-3}"
  phase=$(cat "$w/install-phase" 2>/dev/null || true)
  case "$phase" in
    preflight|seed|images|helpers|identity|chart-scope|identity-verify|keycloak|gateway-login|gateway-login-auth|gateway-login-profile|gateway-login-provider|sandbox|sandbox-source|sandbox-create|sandbox-create-auth|sandbox-create-policy|sandbox-create-unknown|sandbox-cleanup|sandbox-cleanup-delete|sandbox-cleanup-unverified|sandbox-upload-source|sandbox-upload-input|sandbox-exec|post-sandbox|model-source|agent|verify-deployments|verify-agent|complete)
      text="$text"$'\n'"- Phase: \`$phase\`" ;;
  esac
  if [ "$phase" = agent ]; then
    subphase=$(cat "$w/run-dir/agent-diagnostic-phase" 2>/dev/null || true)
    case "$subphase" in
      preflight|operator_session|namespace|provision_request|provision_status|deployment|turn|verify_reply)
        text="$text"$'\n'"- Agent: \`$subphase\`" ;;
    esac
  fi
  [ -z "$last" ] || text="$text"$'\n'"- Steps passed: $passed; last finished: \`$last\`"
  # A fixer directory without a result means the fixer is working on that round.
  for d in "$w"/fix/round-*; do
    [ -d "$d" ] || continue
    if [ ! -s "$d/out/result.json" ] && [ ! -s "$d/out/error.json" ]; then
      text="$text"$'\n'"- Round $(basename "$d" | sed 's/round-//') failed; the fixer is working on it"
    fi
  done
  if [ "${OCE_NATIVE:-}" != true ] && [ -n "${OCE_GW_DIR:-}" ] && [ -s "$OCE_GW_DIR/name" ]; then
    gw=$(head -n1 "$OCE_GW_DIR/name")
    if [ -e "$OCE_GW_DIR/ready" ]; then text="$text"$'\n'"- Fullsend gateway \`$gw\`: ready"
    elif [ -e "$OCE_GW_DIR/failed" ]; then text="$text"$'\n'"- Fullsend gateway \`$gw\`: failed"
    else text="$text"$'\n'"- Fullsend gateway \`$gw\`: starting"
    fi
  fi
  printf '%s\n\nThis comment is updated about once a minute. The full report follows when the run ends.' "$text"
}

case "${1:-}" in
  set) set_text "${2:?usage: status-comment.sh set TEXT}" ;;
  watch)
    start=$(date +%s)
    while :; do
      set_text "$(progress "$start")"
      sleep "${OCE_STATUS_INTERVAL:-60}"
    done ;;
  progress) progress "${2:-$(date +%s)}" ;;   # for tests
  *) echo "usage: status-comment.sh set TEXT | watch" >&2; exit 2 ;;
esac
exit 0
