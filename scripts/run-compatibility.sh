#!/usr/bin/env bash
# Three attempts at most. Only the sandbox runs a candidate installer.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${WORK_DIR:?}" "${ISSUE:?}" "${OCE_GW_DIR:?}" "${REPOSITORY:?}" "${ENMAAS_API_KEY_FILE:?}"
authorized() {
  if [ "${OCE_TRUSTED_JOB:-}" = yes ]; then
    python3 -I "$ROOT/scripts/trusted_control.py" refresh || return 1
    GH_TOKEN=$(cat "$WORK_DIR/gate-token") python3 -I "$ROOT/scripts/gate.py" --repo "$REPOSITORY" --issue "$ISSUE"
  else
    python3 -I "$ROOT/scripts/gate.py" --repo "$REPOSITORY" --issue "$ISSUE"
  fi
}
base=$(git -C "$ROOT" rev-parse --verify 'HEAD^{commit}')
mkdir -p "$WORK_DIR"; chmod 700 "$WORK_DIR"
candidate=$base
native=${OCE_NATIVE:-false}
fixer=Fullsend
if [ "$native" = true ]; then
  fixer=OpenShell
  if [ "${OCE_PLANT_BUG:-}" = yes ]; then
    # Validation only. Never touch the trusted checkout or publish this history.
    export GIT_INDEX_FILE="$WORK_DIR/validation.index"
    git -C "$ROOT" read-tree "$base"
    fixture=planted-bug
    if [ "${OCE_VERIFY_FIXTURE:-}" = yes ]; then fixture=verification-model; fi
    git -C "$ROOT" apply --cached "tests/fixtures/$fixture.patch"
    candidate=$(git -C "$ROOT" -c user.name=validation -c user.email=test@invalid commit-tree "$(git -C "$ROOT" write-tree)" -p "$base" -m validation)
    unset GIT_INDEX_FILE
  fi
fi
tested_sha=
upstream_key=$ENMAAS_API_KEY_FILE
relay_cleanup() {
  rc=$?
  if [ -e "$WORK_DIR/relay.json" ] || [ -e "$WORK_DIR/relay.token" ]; then
    python3 -I "$ROOT/scripts/oce_relay.py" stop "$WORK_DIR" || rc=1
  fi
  exit "$rc"
}
trap relay_cleanup EXIT
: > "$WORK_DIR/fixes.jsonl"
: > "$WORK_DIR/rounds.tsv"
: > "$WORK_DIR/candidates.tsv"
: > "$WORK_DIR/verification.tsv"
started=$(date +%s)
if [ -n "${OCE_COMMIT:-}" ]; then
  [[ "$OCE_COMMIT" =~ ^[0-9a-f]{7,40}$ ]] || { echo 'invalid OCE commit' >&2; exit 1; }
  requested=$OCE_COMMIT
  OCE_COMMIT=$(curl -fsS --max-time 30 "https://api.github.com/repos/openclaw/openclaw-enterprise/commits/$requested" | jq -er .sha)
  [[ "$OCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] && [[ "$OCE_COMMIT" == "$requested"* ]] || { echo 'OCE commit did not resolve' >&2; exit 1; }
  export OCE_COMMIT
fi
result=INCONCLUSIVE
reason='test did not complete'
step=''
category=''
install_detail=''
agent_diag=null
for round in 1 2 3; do
  if ! authorized >/dev/null; then
    result=INCONCLUSIVE; reason='issue authorization was removed or cannot be verified'; break
  fi
  result=INCONCLUSIVE
  agent_diag=null
  diagnosis=
  export OCE_CANDIDATE_SHA=$candidate OCE_ATTEMPT=$round
  # Native OCE uses its own static EnMaaS credential source on every attempt.
  # Never reuse a previous repair sandbox's relay host with the upstream key.
  unset OCE_INFERENCE_PROXY_HOST
  export ENMAAS_API_KEY_FILE=$upstream_key
  if [ "$native" != true ]; then
    if ! OCE_INFERENCE_PROXY_HOST=$(python3 -I "$ROOT/scripts/oce_relay.py" start "$WORK_DIR" "${GITHUB_RUN_ID:-local}-$round" "$upstream_key"); then
      reason='inference relay setup failed'; break
    fi
    export OCE_INFERENCE_PROXY_HOST ENMAAS_API_KEY_FILE="$WORK_DIR/relay.token"
    export OCE_REDACT_FILES="${OCE_REDACT_FILES:-}:$WORK_DIR/relay.token"
  fi
  rm -f "$WORK_DIR/install-phase" "$WORK_DIR/direct-model-ready" "$WORK_DIR/challenge.sha256" "$WORK_DIR/agent-result.json" "$WORK_DIR/owned-install" "$WORK_DIR/cleanup.json"
  rc=0
  round_started=$(date +%s)
  bash "$ROOT/scripts/install-fullsend.sh" > "$WORK_DIR/attempt-$round.log" 2>&1 || rc=$?
  if jq -e --arg sha "$candidate" '.candidate_sha == $sha and (.result == "PASS" or .result == "FAIL")' "$WORK_DIR/agent-result.json" >/dev/null 2>&1; then
    tested_sha=$candidate
  fi
  if [ "$native" != true ] && ! python3 -I "$ROOT/scripts/oce_relay.py" stop "$WORK_DIR"; then
    reason='inference relay cleanup is uncertain'; break
  fi
  unset OCE_INFERENCE_PROXY_HOST
  export ENMAAS_API_KEY_FILE=$upstream_key
  step=$(jq -r '.failed_step // ""' "$WORK_DIR/agent-result.json" 2>/dev/null || true)
  case "$step" in ''|images|postgres|keycloak|callback-prepare|render|install|worker|tenant|model|callback|console|bridge|harness|agent|agent-routes|oidc|oidc-users) ;; *) step=unknown ;; esac
  category=$(jq -r '.failure_category // ""' "$WORK_DIR/agent-result.json" 2>/dev/null || true)
  case "$category" in ''|permission|missing-resource|template|timeout|network|unknown) ;; *) category=unknown ;; esac
  install_detail=$(jq -r '.install_detail // ""' "$WORK_DIR/agent-result.json" 2>/dev/null || true)
  if ! [[ "$install_detail" =~ ^(unknown|preflight|startup-secret|dns-policy|dns-service|dns-vip-policy|helm-setup|bootstrap-secret|helm-install|api-rollout)\ (unknown|secret-guard|security-context|kubernetes-rbac|permission-denied|forbidden|unauthorized)\ (unknown|get|list|watch|create|update|patch|delete)\ (unknown|secrets|configmaps|pods|deployments|services|serviceaccounts|networkpolicies|roles|rolebindings|clusterroles|clusterrolebindings|securitycontextconstraints|jobs|persistentvolumeclaims|events)$ ]]; then install_detail=''; fi
  if [ "$native" = true ]; then
    printf '%s\t%s\n' "$round" "$candidate" >> "$WORK_DIR/candidates.tsv"
  fi
  printf '%s\t%s\t%s\t%s\n' "$round" "$rc" "${step:--}" "$(($(date +%s)-round_started))" >> "$WORK_DIR/rounds.tsv"
  if [ "$native" = true ] && [ "$rc" = 0 ] && ! grep -Eq '^[0-9a-f]{64}$' "$WORK_DIR/challenge.sha256"; then
    reason='independent challenge evidence missing'; break
  fi
  if [ "$rc" = 0 ] && jq -e --arg sha "$candidate" '.result == "PASS" and .exit_code == 0 and .candidate_sha == $sha' "$WORK_DIR/agent-result.json" >/dev/null 2>&1; then
    if [ "${OCE_VERIFY_FIXTURE:-}" = yes ] && { [ "$round" = 1 ] || [ ! -e "$WORK_DIR/verification-repaired" ]; }; then
      reason='verification fixture did not exercise the repair loop'; break
    fi
    result=PASS; reason="installation and agent challenge passed in attempt $round"; break
  fi
  if jq -e --arg sha "$candidate" '.result == "FAIL" and .candidate_sha == $sha' "$WORK_DIR/agent-result.json" >/dev/null 2>&1; then
    result=FAIL; reason='installer failed'
  else
    reason='test outcome could not be verified'
    phase=$(cat "$WORK_DIR/install-phase" 2>/dev/null || true)
    case "$phase" in
      preflight|seed|custom-build|images|helpers|identity|chart-scope|identity-verify|keycloak|gateway-login|gateway-login-auth|gateway-login-profile|gateway-login-provider|sandbox|sandbox-source|sandbox-create|sandbox-create-cli|sandbox-create-auth|sandbox-create-image|sandbox-create-policy|sandbox-create-timeout|sandbox-create-conflict|sandbox-create-provider|sandbox-create-unknown|sandbox-upload-source|sandbox-upload-input|sandbox-exec|sandbox-exec-credential|sandbox-exec-environment|sandbox-exec-entry|sandbox-exec-cli|sandbox-exec-auth|sandbox-exec-timeout|sandbox-exec-workspace|sandbox-exec-source|sandbox-exec-hash-tool|sandbox-exec-hash-mismatch|sandbox-exec-verify|sandbox-exec-setup|sandbox-exec-preflight|sandbox-exec-installer|sandbox-result|sandbox-cleanup|sandbox-cleanup-delete|sandbox-cleanup-unverified|sandbox-envoy-ready|post-sandbox|model-source|agent|verify|verify-deployments|verify-model|verify-model-mismatch|verify-agent)
        reason="test setup or verification stopped at $phase" ;;
    esac
    if [ "$phase" = custom-build ]; then
      subphase=$(cat "$WORK_DIR/custom-build-phase" 2>/dev/null || true)
      case "$subphase" in namespace|service-account|role-binding|config-map|registry-secret|job-create|build|digest|inspection|storage|memory|tls|registry-authorization|network|job-failed|timeout|cleanup)
        reason="custom image build stopped at $subphase" ;;
      esac
    fi
    if [ "$phase" = model-source ]; then
      subphase=$(cat "$WORK_DIR/run-dir/model-source-phase" 2>/dev/null || true)
      case "$subphase" in preflight|operator-session|namespace|endpoint|template-helper|template-create|source-create|source-verify)
        reason="test setup stopped at model-source/$subphase" ;;
      esac
    fi
    if [ "$phase" = agent ]; then
      step=agent
      agent_diag=$(python3 -I "$ROOT/scripts/agent-diagnostics.py" from-run "$WORK_DIR/run-dir" 2>/dev/null || echo null)
    fi
    if [ "$native" = true ] && [ "$rc" != 0 ] && jq -e --arg sha "$candidate" \
        '.result=="PASS" and .exit_code==0 and .candidate_sha==$sha' "$WORK_DIR/agent-result.json" >/dev/null 2>&1; then
      diagnosis=$(printf '%s' "$agent_diag" | python3 -I "$ROOT/scripts/native_verification.py" "$phase" "$WORK_DIR/run-dir") || diagnosis=
      if [ -n "$diagnosis" ]; then
        step=$phase
        reason="step 04 verification failed ($diagnosis)"
        printf '%s\t%s\n' "$round" "$diagnosis" >> "$WORK_DIR/verification.tsv"
      fi
    fi
  fi
  # Preserve the resolved pair across repair attempts even if latest moves.
  if [ -s "$WORK_DIR/run-dir/versions.json" ]; then
    OCE_CONTROLLER_IMAGE=$(jq -er '.oce.controller | select(test("@sha256:[0-9a-f]{64}$"))' "$WORK_DIR/run-dir/versions.json")
    OCE_RUNTIME_IMAGE=$(jq -er '.oce.runtime | select(test("@sha256:[0-9a-f]{64}$"))' "$WORK_DIR/run-dir/versions.json")
    export OCE_CONTROLLER_IMAGE OCE_RUNTIME_IMAGE
  fi
  # Remove only the installation this attempt created. An uncertain cleanup
  # prevents a retry and preserves the candidate for the issue report.
  if ! bash "$ROOT/scripts/run-oce-test.sh" cleanup >/dev/null 2>&1 || ! jq -e '.gone == true' "$WORK_DIR/cleanup.json" >/dev/null; then
    result=INCONCLUSIVE; reason="$reason. Test cleanup is uncertain"; break
  fi
  rm -f "$WORK_DIR/owned-install"
  if [ -e "$WORK_DIR/gateway-provider-cleanup-failed" ]; then
    result=INCONCLUSIVE; reason='test gateway provider cleanup is uncertain'; break
  fi
  # A confirmed agent deployment error is actionable evidence even when the
  # overall test remains inconclusive. The fixer must classify it and may only
  # propose an installer patch; an uncertain setup failure never reaches it.
  actionable=no
  if [ "$result" = FAIL ] || [ -n "$diagnosis" ]; then actionable=yes
  elif [ "$step" = agent ] && printf '%s' "$agent_diag" | jq -e '
      (.deployment_status == "failed" and .deployment_code != "unknown") or
      (.provision_status == "failed" and .provision_code != "unknown")' >/dev/null; then
    actionable=yes
  fi
  [ "$actionable" = yes ] && [ "$round" -lt 3 ] && [ -n "$step" ] && [ "$step" != unknown ] || break
  if ! authorized >/dev/null; then
    result=INCONCLUSIVE; reason='issue authorization was removed or cannot be verified'; break
  fi
  dir="$WORK_DIR/fix/round-$round"
  mkdir -p "$dir/input/repo" "$dir/out"
  git -C "$ROOT" show "$candidate:install-oce.sh" > "$dir/input/repo/install-oce.sh"
  git -C "$ROOT" show "$base:keycloak.sh" > "$dir/input/repo/keycloak.sh"
  cp -R "$ROOT/knowledge" "$dir/input/repo/knowledge"
  printf 'Installer failed at the %s stage. Failure category: %s. No raw logs are provided.\n' "$step" "${category:-unknown}" > "$dir/input/log.txt"
  if [ "$step" = agent ] && [ "$agent_diag" != null ]; then
    printf 'Sanitized agent diagnostics: %s\n' "$agent_diag" >> "$dir/input/log.txt"
  fi
  jq -n --arg step "$step" --argjson round "$round" '{failed_step:$step,round:$round,max_rounds:3}' > "$dir/input/meta.json"
  cp "$ROOT/skills/oce-install-test/SKILL.md" "$dir/input/SKILL.md"
  if [ "$native" = true ]; then
    if [ -n "$diagnosis" ]; then
      printf 'Verification failed: %s\n' "$diagnosis" > "$dir/input/log.txt"
    else
      [ "$result" = FAIL ] || break
      case "$category" in
        missing-resource|template|unknown) ;;
        *) reason='no actionable installer diagnosis'; break ;;
      esac
    fi
    if ! OCE_INFERENCE_PROXY_HOST=$(python3 -I "$ROOT/scripts/oce_relay.py" start "$WORK_DIR" "$GITHUB_RUN_ID-fix-$round" "$upstream_key"); then
      reason='repair relay setup failed'
      relay_phase=$(cat "$WORK_DIR/relay-phase" 2>/dev/null || true)
      case "$relay_phase" in cluster|dns|namespace|resources|rollout|health) reason="$reason ($relay_phase)" ;; esac
      break
    fi
    export OCE_REDACT_FILES="${OCE_REDACT_FILES:-}:$WORK_DIR/relay.token"
    if ! OCE_INFERENCE_PROXY_HOST="$OCE_INFERENCE_PROXY_HOST" timeout 480 bash "$ROOT/scripts/native-agent.sh" fix "$dir" > "$dir/fixer.log" 2>&1; then
      reason='OpenShell repair sandbox or inference failed'; break
    fi
    if ! python3 -I "$ROOT/scripts/oce_relay.py" stop "$WORK_DIR"; then
      reason='repair relay cleanup uncertain'; break
    fi
  elif ! env -i PATH="$PATH" HOME="$HOME" GITHUB_ACTIONS="${GITHUB_ACTIONS:-}" \
      ACTIONS_ID_TOKEN_REQUEST_URL="${ACTIONS_ID_TOKEN_REQUEST_URL:-}" \
      ACTIONS_ID_TOKEN_REQUEST_TOKEN="${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" \
      OCE_GW_DIR="$OCE_GW_DIR" HYPERSHELL_API_URL="${HYPERSHELL_API_URL:-}" \
      CI_PROVIDER="${CI_PROVIDER:-}" FLEET_AUD="${FLEET_AUD:-}" BROKER_SERVICE_ACCOUNT="${BROKER_SERVICE_ACCOUNT:-}" \
      ANTHROPIC_VERTEX_PROJECT_ID="${ANTHROPIC_VERTEX_PROJECT_ID:-}" CLOUD_ML_REGION="${CLOUD_ML_REGION:-}" \
      bash "$ROOT/scripts/fixer-fullsend.sh" "$dir" > "$dir/fixer.log" 2>&1; then
    stage=$(jq -r '.stage // "unknown"' "$dir/out/error.json" 2>/dev/null || echo unknown)
    case "$stage" in gateway|sandbox|result) ;; *) stage=unknown ;; esac
    detail='Fullsend fixer did not complete'
    if grep -Fq 'Preflight dependency check failed' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend preflight dependency check failed'
    elif grep -Fq 'Failed to enable providers v2' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend could not enable gateway providers'
    elif grep -Eiq 'unknown gateway|gateway.*not found' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend could not find its gateway'
    elif grep -Eiq 'unauthenticated|unauthorized|permission denied|forbidden' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend gateway or model authorization failed'
    elif grep -Eiq 'FAIL: (output directory not found|output/agent-result.json not found)' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend agent output was missing'
    elif grep -Eiq 'FAIL: output/agent-result.json is not valid JSON' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend agent output was not valid JSON'
    elif grep -Eiq 'schema validation error' "$dir/fullsend.out" 2>/dev/null; then
      stage=result
      detail='Fullsend agent output did not match the schema'
      diagnostic=$(sed -nE 's/.*FULLSEND_SCHEMA_DIAGNOSTIC field=(root|cause|summary|fix|fresh|patch) rule=(required|additionalProperties|enum|maxLength|type|other).*/\1 \2/p' "$dir/fullsend.out" | tail -n 1)
      if [ -n "$diagnostic" ]; then detail="$detail ($diagnostic)"; fi
    elif grep -Eiq 'validation: failed' "$dir/fullsend.out" 2>/dev/null; then detail='Fullsend output validation failed'; fi
    jq -n --arg stage "$stage" --arg reason "$detail" --argjson round "$round" '{stage:$stage,reason:$reason,round:$round}' > "$WORK_DIR/fixer-error.json"
    reason=$detail; break
  fi
  if ! jq -e '.cause == "script" and .fresh != true' "$dir/out/result.json" >/dev/null || [ ! -s "$dir/out/patch.diff" ]; then
    reason="$fixer did not propose a script fix"; break
  fi
  patch="$dir/out/patch.diff"
  if [ "$(wc -c < "$patch")" -gt 60000 ] ||
      ! bash "$ROOT/scripts/guard-patch.sh" "$patch" >/dev/null 2>&1 ||
      ! python3 -I "$ROOT/scripts/redact.py" < "$patch" > "$dir/redacted.patch" ||
      ! cmp -s "$patch" "$dir/redacted.patch"; then
    reason="$fixer patch was rejected"; break
  fi
  # Keep the protected checkout unchanged. A commit exists before it is tested.
  worktree="$WORK_DIR/candidate-$round"
  git -C "$ROOT" worktree add -q --detach "$worktree" "$candidate"
  if ! git -C "$worktree" apply --check "$patch" || ! git -C "$worktree" apply "$patch" ||
      [ "$(git -C "$worktree" diff --name-only)" != install-oce.sh ] || ! bash -n "$worktree/install-oce.sh"; then
    git -C "$ROOT" worktree remove -f "$worktree" >/dev/null 2>&1 || true
    reason="$fixer patch did not apply safely"; break
  fi
  if [ "${OCE_VERIFY_FIXTURE:-}" = yes ]; then
    # Never retest a validation edit unless it restores the baseline exactly.
    if [ "$diagnosis" != model-config ] || ! git -C "$worktree" diff --quiet "$base" -- install-oce.sh; then
      git -C "$ROOT" worktree remove -f "$worktree"
      reason='validation edit did not restore the original installer'; break
    fi
    touch "$WORK_DIR/verification-repaired"
  fi
  git -C "$worktree" add -- install-oce.sh
  git -C "$worktree" -c user.name='OCE test' -c user.email='oce-test@invalid' commit -qm "Fix OCE installer for issue #$ISSUE"
  candidate=$(git -C "$worktree" rev-parse HEAD)
  git -C "$ROOT" worktree remove -f "$worktree"
  jq -n --argjson round "$round" --arg sha "$candidate" '{round:$round,candidate_sha:$sha,applied:true,cause:"script",summary:"Candidate prepared for retesting",fix:"See candidate commit"}' >> "$WORK_DIR/fixes.jsonl"
  rm -rf "$WORK_DIR/run-dir"
done
jq -n --arg result "$result" --arg reason "$reason" --arg issue "$ISSUE" --arg prefix "${OCE_TEST_PREFIX:-fs$ISSUE}" \
  --arg base "$base" --arg candidate "$candidate" --arg tested "$tested_sha" --arg failed "$step" --arg category "$category" --arg detail "$install_detail" --argjson diag "$agent_diag" --argjson rounds "$round" --argjson seconds "$(($(date +%s)-started))" \
  '{result:$result,reason:$reason,issue:$issue,prefix:$prefix,base_sha:$base,candidate_sha:$candidate,tested_sha:$tested,failed_step:$failed,failure_category:$category,rounds:$rounds,max_rounds:3,seconds:$seconds} + (if $diag == null then {} else {agent_diagnostics:$diag} end) + (if $failed == "install" and $detail != "" then {install_detail:$detail} else {} end)' > "$WORK_DIR/state.json"
[ "$result" = PASS ]
