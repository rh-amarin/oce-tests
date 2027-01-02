#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
repo=$tmp/repo
mkdir -p "$repo/scripts" "$repo/skills/oce-install-test" "$repo/knowledge" "$tmp/work" "$tmp/gateway"
cp "$ROOT/scripts/run-compatibility.sh" "$ROOT/scripts/redact.py" "$ROOT/scripts/agent-diagnostics.py" "$repo/scripts/"
printf '#!/usr/bin/env bash\necho baseline\n' > "$repo/install-oce.sh"
printf '#!/usr/bin/env bash\n' > "$repo/keycloak.sh"
chmod +x "$repo/install-oce.sh"
printf 'notes\n' > "$repo/knowledge/gotchas.md"
printf 'help\n' > "$repo/skills/oce-install-test/SKILL.md"
printf 'import sys; sys.exit(0)\n' > "$repo/scripts/gate.py"
cat > "$repo/scripts/oce_relay.py" <<'EOS'
import pathlib, sys
root = pathlib.Path(sys.argv[2])
if sys.argv[1] == 'start':
    with (root / 'relay-starts').open('a') as starts:
        print(sys.argv[3], file=starts)
    (root / 'relay.token').write_text('temporary-token')
    (root / 'relay.json').write_text('{}')
    print('oce-relay-0123456789abcdef.apps.example.test')
else:
    (root / 'relay.token').unlink(missing_ok=True)
    (root / 'relay.json').unlink(missing_ok=True)
EOS
printf 'upstream-key' > "$tmp/upstream"
cat > "$repo/scripts/install-fullsend.sh" <<'EOS'
#!/usr/bin/env bash
if [ "${OCE_NATIVE:-}" = true ]; then
  [ -z "${OCE_INFERENCE_PROXY_HOST:-}" ] && [ ! -e "$WORK_DIR/relay.token" ] || exit 2
  [ "$(cat "$ENMAAS_API_KEY_FILE")" = upstream-key ] || exit 2
else
  [ -n "${OCE_INFERENCE_PROXY_HOST:-}" ] && [ "$(cat "$ENMAAS_API_KEY_FILE")" = temporary-token ] || exit 2
fi
if [ "${STUB_STOP_PHASE:-}" = model-source ]; then
  printf 'model-source\n' > "$WORK_DIR/install-phase"
  mkdir -p "$WORK_DIR/run-dir"
  printf 'template-create\n' > "$WORK_DIR/run-dir/model-source-phase"
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"PASS",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_STOP_PHASE:-}" = agent ] && [ "${STUB_AGENT_FIX:-no}" = yes ] && [ "$OCE_ATTEMPT" -gt 1 ]; then
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"PASS",exit_code:0,candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  exit 0
fi
if [ "${STUB_STOP_PHASE:-}" = agent ] || [ "${STUB_STOP_PHASE:-}" = agent-unknown ]; then
  printf 'agent\n' > "$WORK_DIR/install-phase"
  mkdir -p "$WORK_DIR/run-dir"
  printf 'provision_status\n' > "$WORK_DIR/run-dir/agent-diagnostic-phase"
  code=AGENT_GATEWAY_UNAVAILABLE
  [ "${STUB_STOP_PHASE:-}" != agent-unknown ] || code=UNRECOGNIZED
  jq -n --arg code "$code" '{data:{status:"failed",error:{code:$code,message:"secret-token"}}}' > "$WORK_DIR/run-dir/agent-provision-status.json"
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"PASS",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_STOP_PHASE:-}" = envoy ]; then
  printf 'sandbox-envoy-ready\n' > "$WORK_DIR/install-phase"
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"PASS",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_STOP_PHASE:-}" = exec ]; then
  printf 'sandbox-exec-entry\n' > "$WORK_DIR/install-phase"
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"INCONCLUSIVE",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_STOP_PHASE:-}" = identity ]; then
  printf 'identity\n' > "$WORK_DIR/install-phase"
  printf '{"oce":{"revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}\n' > "$WORK_DIR/versions.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_STOP_PHASE:-}" = gateway-profile ]; then
  printf 'gateway-login-profile\n' > "$WORK_DIR/install-phase"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_STOP_PHASE:-}" = gateway-cleanup ]; then
  printf 'sandbox-exec-installer\n' > "$WORK_DIR/install-phase"
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"FAIL",failed_step:"render",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  : > "$WORK_DIR/gateway-provider-cleanup-failed"
  exit 1
fi
if [ -n "${STUB_NATIVE:-}" ] && [ "$STUB_NATIVE" != evidence ]; then printf '%064d\n' 0 > "$WORK_DIR/challenge.sha256"; fi
if [ "${STUB_NATIVE:-}" = install-detail ]; then
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"FAIL",failed_step:"install",failure_category:"permission",install_detail:"helm-install kubernetes-rbac create secrets",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "${STUB_NATIVE:-}" = repair ] && [ "$OCE_ATTEMPT" = 1 ]; then
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"FAIL",failed_step:"render",failure_category:"missing-resource",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
if [ "$OCE_ATTEMPT" = 1 ] && [ "${STUB_NATIVE:-}" != pass ] && [ "${STUB_NATIVE:-}" != evidence ]; then
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"FAIL",failed_step:"render",failure_category:"permission",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
  : > "$WORK_DIR/owned-install"
  exit 1
fi
jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"PASS",exit_code:0,candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
EOS
cat > "$repo/scripts/run-oce-test.sh" <<'EOS'
#!/usr/bin/env bash
printf '{"gone":true}\n' > "$WORK_DIR/cleanup.json"
EOS
cat > "$repo/scripts/guard-patch.sh" <<'EOS'
#!/usr/bin/env bash
exit 0
EOS
cat > "$repo/scripts/fixer-fullsend.sh" <<'EOS'
#!/usr/bin/env bash
set -e
if grep -q 'stage. Failure category: permission' "$1/input/log.txt"; then :
elif grep -q 'Sanitized agent diagnostics:' "$1/input/log.txt" && grep -q 'AGENT_GATEWAY_UNAVAILABLE' "$1/input/log.txt"; then
  ! grep -q 'secret-token' "$1/input/log.txt"
else exit 1; fi
if [ -e "$OCE_GW_DIR/fixer-fail" ]; then
  printf 'Failed to enable providers v2: secret-token\n' > "$1/fullsend.out"
  printf '{"stage":"sandbox","reason":"secret-token"}\n' > "$1/out/error.json"
  exit 1
fi
if [ -e "$OCE_GW_DIR/fixer-output-missing" ]; then
  printf 'FAIL: output/agent-result.json not found\nsecret-token\n' > "$1/fullsend.out"
  printf '{"stage":"result","reason":"secret-token"}\n' > "$1/out/error.json"
  exit 1
fi
if [ -e "$OCE_GW_DIR/fixer-schema-error" ]; then
  printf 'FULLSEND_SCHEMA_DIAGNOSTIC field=patch rule=type\nFAIL: schema validation error: secret-token\n' > "$1/fullsend.out"
  printf '{"stage":"sandbox","reason":"secret-token"}\n' > "$1/out/error.json"
  exit 1
fi
printf '{"cause":"script","fresh":false}\n' > "$1/out/result.json"
{ printf '%s\n' '--- a/install-oce.sh' '+++ b/install-oce.sh' '@@ -1,2 +1,2 @@' ' #!/usr/bin/env bash' '-echo baseline' '+echo fixed'; } > "$1/out/patch.diff"
EOS
git -C "$repo" init -q
git -C "$repo" add .
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm base
export WORK_DIR="$tmp/work" ISSUE=7 OCE_GW_DIR="$tmp/gateway" OCE_TEST_PREFIX=fs7 REPOSITORY=example/test GH_TOKEN=dummy ENMAAS_API_KEY_FILE="$tmp/upstream"
bash "$repo/scripts/run-compatibility.sh"
jq -e '.result == "PASS" and .rounds == 2 and .candidate_sha != .base_sha' "$WORK_DIR/state.json" >/dev/null
candidate=$(jq -r .candidate_sha "$WORK_DIR/state.json")
base=$(jq -r .base_sha "$WORK_DIR/state.json")
[ "$(git -C "$repo" diff --name-only "$base" "$candidate")" = install-oce.sh ]
[ "$(git -C "$repo" rev-parse HEAD)" = "$base" ]
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=identity bash "$repo/scripts/run-compatibility.sh"; then echo 'incomplete setup was accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test setup or verification stopped at identity" and .tested_sha == ""' "$WORK_DIR/state.json" >/dev/null
jq -e '.oce.revision == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"' "$WORK_DIR/versions.json" >/dev/null
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=gateway-profile bash "$repo/scripts/run-compatibility.sh"; then echo 'failed gateway profile accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test setup or verification stopped at gateway-login-profile"' "$WORK_DIR/state.json" >/dev/null
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=gateway-cleanup bash "$repo/scripts/run-compatibility.sh"; then echo 'uncertain gateway cleanup accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test gateway provider cleanup is uncertain"' "$WORK_DIR/state.json" >/dev/null
[ ! -d "$WORK_DIR/fix" ]
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=exec bash "$repo/scripts/run-compatibility.sh"; then echo 'incomplete exec was accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test setup or verification stopped at sandbox-exec-entry" and .tested_sha == ""' "$WORK_DIR/state.json" >/dev/null
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=envoy bash "$repo/scripts/run-compatibility.sh"; then echo 'unverified envoy accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test setup or verification stopped at sandbox-envoy-ready"' "$WORK_DIR/state.json" >/dev/null
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"; touch "$OCE_GW_DIR/fixer-fail"
if bash "$repo/scripts/run-compatibility.sh"; then echo 'failed fixer accepted' >&2; exit 1; fi
jq -e '.result == "FAIL" and .failure_category == "permission" and .reason == "Fullsend could not enable gateway providers"' "$WORK_DIR/state.json" >/dev/null
jq -e '.stage == "sandbox" and .reason == "Fullsend could not enable gateway providers" and .round == 1' "$WORK_DIR/fixer-error.json" >/dev/null
! grep -q 'secret-token' "$WORK_DIR/fixer-error.json" "$WORK_DIR/state.json"
bash "$ROOT/scripts/render-report.sh" "$WORK_DIR" https://example.invalid/run "" > "$tmp/report"
grep -q 'Failure category.*permission' "$tmp/report"
grep -q 'fixer did not return a validated result' "$tmp/report"
! grep -q 'secret-token' "$tmp/report"
rm -f "$OCE_GW_DIR/fixer-fail"
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"; touch "$OCE_GW_DIR/fixer-output-missing"
if bash "$repo/scripts/run-compatibility.sh"; then echo 'missing fixer output accepted' >&2; exit 1; fi
jq -e '.reason == "Fullsend agent output was missing"' "$WORK_DIR/state.json" >/dev/null
if grep -q 'secret-token' "$WORK_DIR/fixer-error.json" "$WORK_DIR/state.json"; then echo 'missing-output report exposed data' >&2; exit 1; fi
rm -f "$OCE_GW_DIR/fixer-output-missing"
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"; touch "$OCE_GW_DIR/fixer-schema-error"
if bash "$repo/scripts/run-compatibility.sh"; then echo 'invalid fixer output accepted' >&2; exit 1; fi
jq -e '.reason == "Fullsend agent output did not match the schema (patch type)"' "$WORK_DIR/state.json" >/dev/null
jq -e '.stage == "result"' "$WORK_DIR/fixer-error.json" >/dev/null
if grep -q 'secret-token' "$WORK_DIR/fixer-error.json" "$WORK_DIR/state.json"; then echo 'schema-error report exposed data' >&2; exit 1; fi
rm -f "$OCE_GW_DIR/fixer-schema-error"
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
STUB_STOP_PHASE=agent STUB_AGENT_FIX=yes bash "$repo/scripts/run-compatibility.sh"
jq -e '.result == "PASS" and .rounds == 2 and .candidate_sha != .base_sha and (has("agent_diagnostics")|not)' "$WORK_DIR/state.json" >/dev/null
! grep -q 'secret-token' "$WORK_DIR/fix/round-1/input/log.txt" "$WORK_DIR/state.json"
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=agent-unknown bash "$repo/scripts/run-compatibility.sh"; then echo 'unverified agent accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .agent_diagnostics.provision_code == "unknown"' "$WORK_DIR/state.json" >/dev/null
[ ! -d "$WORK_DIR/fix" ]
rm -rf "$WORK_DIR"; mkdir -p "$WORK_DIR"
if STUB_STOP_PHASE=model-source bash "$repo/scripts/run-compatibility.sh"; then echo 'failed model source accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test setup stopped at model-source/template-create"' "$WORK_DIR/state.json" >/dev/null
echo 'Compatibility retry checks passed.'

# Exercise failure-only repair and the shared candidate loop.
cat > "$repo/scripts/native-agent.sh" <<'EOS'
set -eu
[ -s "$WORK_DIR/relay.token" ]
[ "$OCE_INFERENCE_PROXY_HOST" = oce-relay-0123456789abcdef.apps.example.test ]
echo "$1" >> "$WORK_DIR/actions"
jq -e '.result == "FAIL" and .failure_category == "missing-resource"' "$WORK_DIR/agent-result.json" >/dev/null
jq -e '.gone == true' "$WORK_DIR/cleanup.json" >/dev/null
if [ "$1" = fix ]; then
  printf '{"cause":"script","fresh":false}\n' > "$2/out/result.json"
  printf '%s\n' '--- a/install-oce.sh' '+++ b/install-oce.sh' '@@ -1,2 +1,2 @@' ' #!/usr/bin/env bash' '-echo baseline' '+echo fixed' > "$2/out/patch.diff"
fi
EOS
export OCE_NATIVE=true GITHUB_RUN_ID=99 OCE_INFERENCE_PROXY_HOST=stale.invalid
for scenario in pass repair permission evidence install-detail; do
  WORK_DIR="$tmp/native-$scenario"
  mkdir "$WORK_DIR"
  rc=0
  STUB_NATIVE=$scenario bash "$repo/scripts/run-compatibility.sh" || rc=$?
  [ ! -e "$WORK_DIR/relay.token" ]
  if [ "$scenario" != repair ]; then
    [ ! -e "$WORK_DIR/actions" ] && [ ! -e "$WORK_DIR/relay-starts" ] || exit 1
  else
    [ "$(cat "$WORK_DIR/relay-starts")" = 99-fix-1 ]
  fi
  case "$scenario" in
    pass) [ "$rc" = 0 ]; jq -e '.rounds==1 and .tested_sha==.base_sha' "$WORK_DIR/state.json" >/dev/null ;;
    repair)
      [ "$rc" = 0 ]
      [ "$(cat "$WORK_DIR/actions")" = fix ]
      jq -e '.rounds==2 and .candidate_sha==.tested_sha and .tested_sha!=.base_sha' "$WORK_DIR/state.json" >/dev/null ;;
    evidence) [ "$rc" != 0 ]; jq -e '.result=="INCONCLUSIVE"' "$WORK_DIR/state.json" >/dev/null ;;
    permission) [ "$rc" != 0 ] ;;
    install-detail)
      [ "$rc" != 0 ]
      jq -e '.install_detail == "helm-install kubernetes-rbac create secrets"' "$WORK_DIR/state.json" >/dev/null
      ISSUE=118 RUN_URL=https://example.invalid/run bash "$ROOT/scripts/native-report.sh" "$WORK_DIR" > "$tmp/native-report"
      grep -q 'phase `helm-install`; reason `kubernetes-rbac`; verb `create`; resource `secrets`' "$tmp/native-report" ;;
  esac
done

# Exercise the exact validation fixture, actual Git commits and guard. Stub
# only the sandbox installation, external calls and the model's response.
mkdir -p "$repo/tests/fixtures"
cp "$ROOT/tests/fixtures/verification-model.patch" "$repo/tests/fixtures/"
cp "$ROOT/install-oce.sh" "$repo/"
cp "$ROOT/scripts/"{native_agent.py,native_verification.py,guard-patch.sh,native-report.sh} "$repo/scripts/"
cat > "$repo/scripts/install-fullsend.sh" <<'EOS'
set -eu
mkdir -p "$WORK_DIR/run-dir"
echo "$OCE_CANDIDATE_SHA" >> "$WORK_DIR/installs"
touch "$WORK_DIR/owned-install"
jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"PASS",exit_code:0,candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
if [ "$OCE_ATTEMPT" = 1 ]; then
  git -C "$(dirname "$0")" show "$OCE_CANDIDATE_SHA:install-oce.sh" | grep -F 'model_host/v11' >/dev/null
  echo "${STUB_PHASE:-verify-model-mismatch}" > "$WORK_DIR/install-phase"
  exit 1
fi
git -C "$(dirname "$0")" show "$OCE_CANDIDATE_SHA:install-oce.sh" | cmp - "$(dirname "$0")/../install-oce.sh"
printf '%064d\n' 0 > "$WORK_DIR/challenge.sha256"
EOS
cat > "$repo/scripts/native-agent.sh" <<'EOS'
set -eu
jq -e '.gone == true' "$WORK_DIR/cleanup.json" >/dev/null
grep -qx 'Verification failed: model-config' "$2/input/log.txt"
printf '%s\n' '{"action":"repair","old":"$model_host/v11","new":"$model_host/v1"}' |
  python3 -I "$(dirname "$0")/native_agent.py" patch "$2"
EOS
git -C "$repo" add .
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm verification
export OCE_PLANT_BUG=yes OCE_VERIFY_FIXTURE=yes RUN_URL=https://example.invalid
WORK_DIR="$tmp/verification"
bash "$repo/scripts/run-compatibility.sh"
jq -e '.rounds==2 and .result=="PASS" and .candidate_sha==.tested_sha and .tested_sha!=.base_sha' "$WORK_DIR/state.json" >/dev/null
[ "$(sort -u "$WORK_DIR/installs" | wc -l)" -eq 2 ]
bash "$repo/scripts/native-report.sh" "$WORK_DIR" > "$tmp/verification.md"
grep -q 'step 04 failed' "$tmp/verification.md"
grep -q 'restored the original installer' "$tmp/verification.md"
grep -q 'No PR or merge' "$tmp/verification.md"
for phase in verify-deployments model-source verify-agent; do
  WORK_DIR="$tmp/negative-$phase"
  if STUB_PHASE=$phase bash "$repo/scripts/run-compatibility.sh"; then exit 1; fi
  [ ! -e "$WORK_DIR/relay-starts" ]
done
echo 'Step 04 repair and fresh step 02 install passed.'
