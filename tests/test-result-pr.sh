#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
repo=$tmp/repo bare=$tmp/remote.git
mkdir -p "$repo/scripts" "$tmp/work" "$tmp/bin"
cp "$ROOT/scripts/result_metadata.py" "$ROOT/scripts/open-learning-pr.sh" "$ROOT/scripts/native-report.sh" "$repo/scripts/"
printf '#!/bin/sh\necho baseline\n' > "$repo/install-oce.sh"
chmod +x "$repo/install-oce.sh"
git init --bare -q "$bare"
git -C "$repo" init -q
git -C "$repo" add .
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
git -C "$repo" push -q "file://$bare" "$base:refs/heads/main"
git -C "$repo" config "url.file://$bare.insteadOf" https://github.com/example/test.git
git -C "$repo" checkout -qb fix
printf '#!/bin/sh\necho fixed\n' > "$repo/install-oce.sh"
git -C "$repo" add install-oce.sh
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm fix
candidate=$(git -C "$repo" rev-parse HEAD)
git -C "$repo" checkout -q --detach "$base"
cat > "$tmp/bin/gh" <<'EOS'
#!/usr/bin/env bash
printf 'https://github.com/example/test/pull/1\n'
EOS
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" GH_TOKEN=dummy REPOSITORY=example/test ISSUE=7 GITHUB_RUN_ID=99 RUNNER_TEMP="$tmp" OCE_CHANNEL=latest
jq -n --arg base "$base" --arg candidate "$candidate" '{result:"PASS",base_sha:$base,candidate_sha:$candidate,tested_sha:$candidate}' > "$tmp/work/state.json"
printf '{"gone":true}\n' > "$tmp/work/cleanup.json"
bash "$repo/scripts/open-learning-pr.sh" "$tmp/work" > /dev/null
head=$(git --git-dir "$bare" rev-parse refs/heads/oce-agent/issue-7)
[ "$(git --git-dir "$bare" rev-parse "$head^")" = "$candidate" ]
git --git-dir "$bare" show "$head:results/index.json" | jq -e --arg sha "$candidate" '.tests["7"].tested_commit == $sha and .tests["7"].result == "PASS"' >/dev/null
# Updating a bot-owned result is a fast-forward merge with the tested commit.
old_head=$head
bash "$repo/scripts/open-learning-pr.sh" "$tmp/work" > /dev/null
head=$(git --git-dir "$bare" rev-parse refs/heads/oce-agent/issue-7)
[ "$(git --git-dir "$bare" rev-parse "$head^1")" = "$old_head" ]
[ "$(git --git-dir "$bare" rev-parse "$head^2")" = "$candidate" ]
# A human change on that branch must never be overwritten.
git clone -q -b oce-agent/issue-7 "file://$bare" "$tmp/human"
printf 'human change\n' > "$tmp/human/notes"
git -C "$tmp/human" add notes
git -C "$tmp/human" -c user.name=human -c user.email=human@example.invalid commit -qm human
git -C "$tmp/human" push -q origin HEAD
after_human=$(git --git-dir "$bare" rev-parse refs/heads/oce-agent/issue-7)
if bash "$repo/scripts/open-learning-pr.sh" "$tmp/work" >/dev/null 2>&1; then echo 'human branch change was overwritten' >&2; exit 1; fi
[ "$(git --git-dir "$bare" rev-parse refs/heads/oce-agent/issue-7)" = "$after_human" ]
export ISSUE=8 GITHUB_RUN_ID=100
jq -n --arg base "$base" --arg candidate "$candidate" '{result:"INCONCLUSIVE",base_sha:$base,candidate_sha:$candidate,tested_sha:$candidate}' > "$tmp/work/state.json"
bash "$repo/scripts/open-learning-pr.sh" "$tmp/work" > /dev/null
head=$(git --git-dir "$bare" rev-parse refs/heads/oce-agent/issue-8)
[ "$(git --git-dir "$bare" rev-parse "$head^")" = "$base" ]
[ "$(git --git-dir "$bare" rev-parse refs/heads/oce-candidate/issue-8-run-100)" = "$candidate" ]
grep -q "$candidate" "$tmp/work/proposed-url"
# A native inconclusive result with verified cleanup opens a draft without a challenge.
export ISSUE=9 GITHUB_RUN_ID=101 OCE_NATIVE=true RUN_URL=https://github.com/example/test/actions/runs/101
jq -n --arg base "$base" '{result:"INCONCLUSIVE",reason:"test setup stopped at images (image manifest not found)",rounds:1,base_sha:$base,candidate_sha:$base,tested_sha:""}' > "$tmp/work/state.json"
touch "$tmp/work/native-clean" "$tmp/work/trusted-result-received"
rm -f "$tmp/work/challenge.sha256" "$tmp/work/proposed-url"
bash "$repo/scripts/open-learning-pr.sh" "$tmp/work" > /dev/null
head=$(git --git-dir "$bare" rev-parse refs/heads/oce-agent/issue-9)
git --git-dir "$bare" show "$head:results/index.json" | jq -e '.tests["9"].result == "INCONCLUSIVE" and (.tests["9"].findings | index("Image resolution failed: the requested image manifest was not found."))' >/dev/null
rm "$tmp/work/native-clean"
export ISSUE=10
if bash "$repo/scripts/open-learning-pr.sh" "$tmp/work" >/dev/null 2>&1; then echo 'unverified cleanup was accepted' >&2; exit 1; fi
echo 'Result PR checks passed.'
