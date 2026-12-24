#!/usr/bin/env bash
# Fixer through fullsend (option A of docs/plan-fullsend-agent.md, C6): the
# oce-fixer agent runs in an OpenShell sandbox on the throwaway hyp0 gateway that
# scripts/hosted/gateway-up.sh made. Claude reaches Vertex through the gateway's
# google-cloud provider; no key enters the sandbox.
#
# Usage: fixer-fullsend.sh FIX_DIR    (called by run-oce-test.sh as OCE_FIXER_CMD)
#
# In:  FIX_DIR/input/{repo/,log.txt,meta.json,SKILL.md} (redacted by the controller)
# Out: FIX_DIR/out/result.json and FIX_DIR/out/patch.diff. Sandbox files do not
#      come back, so the agent puts its diff in the result JSON and the trusted
#      post-script (.fullsend/scripts/post-oce-fixer.sh) splits it out.
# Env: OCE_GW_DIR (from gateway-up.sh), ANTHROPIC_VERTEX_PROJECT_ID, CLOUD_ML_REGION
# No install secret is present here: the controller passes none.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=$(cd "${1:?usage: fixer-fullsend.sh FIX_DIR}" && pwd)
: "${OCE_GW_DIR:?Set OCE_GW_DIR}"
mkdir -p "$D/out"
rm -f "$D/out/result.json" "$D/out/patch.diff" "$D/out/error.json"
# fixer_error STAGE REASON: tell the controller why the fixer could not do its
# job, for the issue report. STAGE is gateway, sandbox or result.
fixer_error() {
  jq -n --arg stage "$1" --arg reason "$2" '{stage:$stage, reason:$reason}' > "$D/out/error.json"
  echo "fixer: $2" >&2
  exit 1
}

# run_summary GATEWAY RC SECONDS -> out/run.json: what the fullsend run did, for
# the issue report. Read from fullsend's own output; nothing secret is in it.
run_summary() {
  local f=$D/fullsend.out
  pick() { sed -n "s/.*$1.*/\\1/p" "$f" | tail -n1; }
  jq -n --arg gateway "$1" --argjson exit "$2" --argjson seconds "$3" \
    --arg fullsend "$(fullsend --version 2>/dev/null | head -n1)" \
    --arg runtime "$(pick 'Runtime: \([a-z0-9._-]*\)')" \
    --arg model "$(pick 'Model: \([A-Za-z0-9._-]*\)')" \
    --arg effort "$(pick 'Effort: \([a-z]*\)')" \
    --arg cost "$(pick 'Cost: \(\$[0-9.]*\)')" \
    --arg agent_time "$(pick 'Agent exited with code [0-9]* (\([0-9.]*s\))')" \
    --arg agent_exit "$(pick 'Agent exit code: \([0-9]*\)')" \
    --arg validation "$(pick 'Validation: \([a-z]*\)')" \
    --arg trace "$(pick 'Trace ID: \([0-9a-f-]*\)')" \
    --arg sanitized "$(grep -c 'Sanitized' "$f" 2>/dev/null || true)" \
    '{gateway:$gateway, fullsend_exit:$exit, seconds:$seconds, fullsend:$fullsend, runtime:$runtime,
      model:$model, effort:$effort, cost:$cost, agent_time:$agent_time, agent_exit:$agent_exit,
      validation:$validation, trace_id:$trace, sanitized:$sanitized}' > "$D/out/run.json" 2>/dev/null || true
}

# The gateway is made in the background at the start of the run. Wait for it;
# the controller's timeout bounds this wait.
while [ ! -e "$OCE_GW_DIR/ready" ]; do
  if [ -e "$OCE_GW_DIR/failed" ]; then
    fixer_error gateway "$(head -c 300 "$OCE_GW_DIR/failed")"
  fi
  sleep 5
done
gw=$(cat "$OCE_GW_DIR/name")
# A broker gateway token lives at most 180 s: log in now and renew every 120 s
# while fullsend runs.
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" >/dev/null ||
  fixer_error gateway "could not log in to the fullsend gateway $gw"
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" --loop 120 >/dev/null &
renew=$!
trap 'kill "$renew" 2>/dev/null || true; wait "$renew" 2>/dev/null || true' EXIT

# The repository copy the agent edits. fullsend gives it to the sandbox as the
# target repository; a base commit lets the agent produce a clean diff.
ws=$D/work
rm -rf "$ws"; cp -R "$D/input/repo" "$ws"
git -C "$ws" init -q && git -C "$ws" add -A &&
  git -C "$ws" -c user.name=fixer -c user.email=fixer@localhost commit -qm base

# Under GITHUB_ACTIONS fullsend wants a credential file for a Vertex agent. A
# placeholder satisfies it; the real key is only on the gateway.
gac=$D/gac-placeholder.json
printf '{"type":"service_account","note":"placeholder: Vertex credentials live in the gateway provider"}\n' > "$gac"

rc=0; t0=$SECONDS
( cd "$ws" && OCE_FIX_DIR=$D OPENSHELL_GATEWAY=$gw FULLSEND_GATEWAY_NAME=$gw \
    GOOGLE_APPLICATION_CREDENTIALS=$gac \
    fullsend run oce-fixer --fullsend-dir "$ROOT/.fullsend" --target-repo . ) 2>&1 | tee "$D/fullsend.out" || rc=$?
rm -f "$gac"
run_summary "$gw" "$rc" $((SECONDS - t0))
if [ ! -s "$D/out/result.json" ]; then
  [ "$rc" = 0 ] && fixer_error result "the agent ran but gave no result that passed the schema check"
  fixer_error sandbox "fullsend run oce-fixer failed (exit $rc) before a valid result"
fi
[ -e "$D/out/patch.diff" ] || : > "$D/out/patch.diff"
exit 0
