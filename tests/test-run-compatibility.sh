#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
repo=$tmp/repo
mkdir -p "$repo/scripts" "$repo/skills/oce-install-test" "$repo/knowledge" "$tmp/work" "$tmp/gateway"
cp "$ROOT/scripts/run-compatibility.sh" "$ROOT/scripts/redact.py" "$repo/scripts/"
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
if [ "$OCE_ATTEMPT" = 1 ]; then
  jq -n --arg candidate "$OCE_CANDIDATE_SHA" '{result:"FAIL",failed_step:"render",candidate_sha:$candidate}' > "$WORK_DIR/agent-result.json"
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
if STUB_STOP_PHASE=exec bash "$repo/scripts/run-compatibility.sh"; then echo 'incomplete exec was accepted' >&2; exit 1; fi
jq -e '.result == "INCONCLUSIVE" and .reason == "test setup or verification stopped at sandbox-exec-entry" and .tested_sha == ""' "$WORK_DIR/state.json" >/dev/null
echo 'Compatibility retry checks passed.'
