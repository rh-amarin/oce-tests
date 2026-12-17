# Plan: OCE install test as a fullsend agent (issue-triggered)

Status: plan only. Nothing built, pushed or applied. After approval, copy this
text to `rh-amarin/oce-tests/docs/plan-fullsend-agent.md` (plan mode did not
allow writing there).

## Answer first

1. Yes, this is feasible with the pieces HyperShell already has.
2. Put the code in `openshift-online/hypershell-oce` (empty and private today). Vendor `install-oce.sh` and `keycloak.sh` into it. Do not clone them at run time.
3. A deterministic script (not the model) runs the install, counts rounds and time, and always deletes the install. The model is called only after a failure, to fix the script. It never holds the secrets.
4. Every script fix and every new finding goes into a pull request. A human merges it.
5. Biggest unknowns: can a GitHub runner reach the `oce-test` API server, and how the fixer agent gets Vertex access for this repo. Both are in "Open questions".

## Context

- OCE install tests run by hand today with `install-oce.sh` and `keycloak.sh` (public repo `rh-amarin/oce-tests`). They install OCE on the IBM ROKS cluster `oce-test`, on the `latest` images, with SSO through Keycloak. Sandboxes run on the hyp1 gateway.
- The user wants this run on its own when someone opens an issue, and wants the run to repair the script when a step breaks.
- Standing rules that bind this plan: `oce-test` is ours to install and destroy. hyp1 is read-only. Never print or commit secrets. ASCII hyphens only. Scripts work on bash 3.2. Commit trailer is `Assisted-by: Claude ...`.

## What I found (research)

HyperShell fullsend, read in `/Users/amarin/work/github/hypershell/ushell/main`:

- An agent is three files: a harness `.fullsend/harness/<name>.yaml` (image, providers, env, `timeout_minutes`, `trigger` CEL, schema), a prompt `.fullsend/agents/<name>.md`, and registration in `.fullsend/config.yaml`. Shared: `policies/base.yaml`, `profiles/*.yaml`, `providers/*.yaml`, `schemas/*.json`.
- `update-openshell` is the closest model: it runs a skill, opens a PR with a label, never merges, and folds lessons back into its own skill "in the same change". That is the self-improvement pattern to copy.
- Hosted run: `.github/workflows/fullsend.yml`. Job `plan` applies an authorization gate (`hosted_dispatch.py gate`: open issue, scope label, `agent/allowed` label, applied by a human with write permission). Job `item` creates a disposable gateway on hyp0, runs the agent, deletes the gateway. One run per issue. Failure backoff 30/60/120 min. Three failures give `agent/blocked`.
- Credentials reach the sandbox only as placeholders. The sandbox proxy swaps in the real value on egress, only for the hosts a provider profile lists. GitHub App keys live in AWS Secrets Manager and are read with GitHub OIDC then AWS STS. Vertex refresh material stays on the gateway.
- Sandbox network is deny-by-default. Hosts are allowed per provider profile.

OCE test scripts, read in `~/work/github/rh-amarin/oce-tests`:

- `install-oce.sh run` does images, postgres, keycloak client, render, install, worker, tenant, model, callback, console, agent, SSO users, report. `delete PREFIX` needs `CONFIRM=yes`. `FROM=<step>` resumes. `FRESH=yes` starts clean.
- Inputs it reads from files, so placeholders cannot work for them: `KUBECONFIG`, `SA_FILE` (hyp1 gateway service account JSON), `ENMAAS_API_KEY_FILE`, `KEYCLOAK_ADMIN_CLIENT_ID/SECRET`.
- Tools it needs: `kubectl`, `helm`, `jq`, `openssl`, `node`, `curl`, `skopeo`, `go` (builds `occ`), `git`.
- It needs a git checkout of the OCE source (`OCE_REPO`) at the image revision. `HYPERSHELL_REPO` and `GITOPS_REPO` are optional (version report only).
- It refuses kube contexts other than `oce-test`.

Target repo `openshift-online/hypershell-oce`: private, empty, you are admin. We build from scratch.

## Design decisions

### D1. Where the scripts live: vendor them

1. Copy `install-oce.sh`, `keycloak.sh` into `hypershell-oce/scripts/oce/`. Record the source commit in `scripts/oce/VENDORED_FROM`.
2. Why not clone at run time: code from a public repo would run with the cluster and Keycloak secrets, without review. One push there would be a supply-chain hole.
3. Why not a submodule: the agent must edit the scripts and open a PR in the same repo. A submodule makes that a two-repo dance.
4. Cost: `rh-amarin/oce-tests` and the vendored copy can drift. Decide in Open question 2.

### D2. Who runs what: the controller runs, the model only fixes

```
issue labeled -> plan (gate) -> run job
  run-oce-test.sh (controller, no model):
    deadline = now + 30 min ; round = 0
    loop:
      run install-oce.sh (secrets in files, 0600, runner only)
      pass  -> go to report
      fail and round < 3 and time left ->
          scrub log, call fixer agent (sandbox, no secrets, log + scripts only)
          guard the returned patch, apply, round += 1, resume with FROM=<failed step>
      else  -> stop, report fail
    always: install-oce.sh delete fs<issue>  (CONFIRM=yes)
    always: post redacted report on the issue
    if fixes or findings: open the learning PR
```

- The cap is in the controller: `rounds <= 3` and a wall-clock deadline of 30 minutes from start. The model cannot change either. Whichever hits first stops the loop.
- A install attempt runs under `timeout` equal to the time left. A timeout counts as a failure of that round.
- Cleanup has its own fixed 10-minute budget outside the 30 minutes. It runs in an `if: always()` step. The workflow also has a hard `timeout-minutes: 60`.
- Fallback if the runner cannot reach `oce-test` (Open question 1): run the whole controller inside a fullsend sandbox. Then the secrets enter the sandbox as env and files. That is weaker. Add output redaction and a path deny-list for `~/.secrets`.

### D3. Trigger and who may trigger

1. A person with write access applies the label `agent/oce-test` to an issue. The issue is made from the form `.github/ISSUE_TEMPLATE/oce-test.yml`.
2. The gate (copied from `hosted_dispatch.py gate`) checks: issue is open, label present, the labeler is a human (`type == User`, not `[bot]`), and `repos/<repo>/collaborators/<login>/permission` shows write, maintain or admin. It re-checks right before the run starts.
3. Also allow a comment command `/oce-test` by a writer. Same gate. Phase 2, not needed first.
4. Form fields, all optional: channel (default `latest`), `OCE_COMMIT`, `ENVOY_VERSION`, SSO emails. The controller validates each field with a strict regex (`^[a-z0-9._-]{1,32}$`, `^[0-9a-f]{7,40}$`, email regex). The issue body is untrusted. It is never passed to the model and never eval'd.
5. Prefix: `fs<issue number>` (for example `fs42`). The script allows 16 characters. The controller refuses any `delete` whose prefix does not match `^fs[0-9]+$`, so it cannot touch the hand-made installs.
6. One run at a time on the cluster: `concurrency: oce-test`, `cancel-in-progress: false`. An active run always finishes.
7. Re-run: remove and re-add the label. Failure backoff and `agent/blocked` as in the hosted workflow.

### D4. Reaching `oce-test`, Keycloak and the gateway

Reachability, to check first (Open question 1):

| Target | From | Needed |
|--------|------|--------|
| `oce-test` API server | runner | public endpoint, or a runner on a network that reaches it |
| Keycloak (infra) | runner | public HTTPS (it is public for sign-in) |
| hyp1 gateway token endpoint and gRPC `gw-<ns>...:443` | runner | public HTTPS |
| EnMaaS endpoint | runner | public or not needed on the runner (OCE calls it from the cluster) |
| `ghcr.io`, `quay.io`, `docker.io`, OCE source | runner | public |

Kube access without an IBM key: a dedicated ServiceAccount `fs-agent` in `oce-test`, with a long-lived token Secret and cluster-admin on that throwaway cluster. The workflow builds a kubeconfig from three secrets, with the context named as the script expects. Cluster-admin is needed because the script creates namespaces, RBAC and SCC bindings. The blast radius is `oce-test` only.

If the fixer runs in a fullsend sandbox, add a provider profile `oce-fixer-egress` listing only the hosts the fixer needs: GitHub API, Vertex. No `oce-test`, no Keycloak. The fixer never needs them because it gets the scrubbed log.

### D5. Retry mechanism (details)

1. Failed step name comes from the script's `==>` step markers and the exit code. The controller records it in `state.json`.
2. Fixer input: scrubbed last 300 log lines, failed step, the vendored scripts, `knowledge/`, round number, time left. Output: a unified diff plus a short JSON (`cause`, `fix`, `confidence`, `knowledge_note`), validated against `schemas/oce-fixer-result.schema.json`.
3. The patch guard (D6) runs before apply. A rejected patch counts as a used round.
4. After apply: `bash -n`, `shellcheck`, a bash 3.2 syntax check (no `declare -A`, no `sed -i`), then resume with `FROM=<failed step>`. If the failure was in a step that left half state, use `FRESH=yes` (the fixer says which, the controller allows it only once).
5. Model cost cap: fixer `timeout_minutes: 10`, effort medium, max 3 calls per run, plus a per-run token budget in the harness if fullsend supports it (check). Workflow variable `OCE_TEST_ENABLED=false` is a kill switch.

### D6. Self-improvement and its guardrails

What is recorded (in the same PR as the script fix):

- `knowledge/findings/<yyyy-mm-dd>-<slug>.md`: symptom, cause, fix, how it was verified, run link.
- `knowledge/gotchas.md`: the short index, one line per finding. The fixer reads it first on every run.
- `skills/oce-install-test/SKILL.md` stays short. It points to `knowledge/`. Rule from `writing-for-agents`: short, plain, no dumps.
- Even a passing run can add a finding (a slow step, a new warning). The controller opens a knowledge-only PR in that case.

Guardrails:

1. The PR is opened by the agent's GitHub App from a branch `oce-agent/issue-<n>`. It never pushes to `main`. Branch protection on `main`: PR required, one human review, CODEOWNERS review on `scripts/`, `skills/`, `.fullsend/`, `.github/`. No auto-merge.
2. Patch allowlist of paths: `scripts/oce/*.sh`, `knowledge/**`. Anything else is rejected.
3. Patch deny patterns, checked by `scripts/guard-patch.sh` on added lines: `set -x`, `xtrace`, `curl`/`wget` to a host not on an allowlist, `eval` of new input, printing of any `*SECRET*`, `*TOKEN*`, `*PASSWORD*`, `*KEY*` variable, removal or weakening of the `CONFIRM=yes` check, the context check, or the prefix guard, `kubectl delete` outside the prefix, any change to `hyp1`-writing commands. Diff size cap (for example 150 changed lines).
4. Secret scan (gitleaks) in the PR checks, plus the same scrubber used for comments.
5. The PR body states what ran, the cause, the fix, and the evidence. Plain short English. Label `agent/reviewable-code`. Trailer `Assisted-by: Claude ...`.
6. The fix is validated by the run itself. If the run did not reach a pass after the fix, the PR says so and is marked draft.
7. Never edit this plan's own guard scripts or the workflow from the fixer. They are outside the allowlist.

### D7. Reporting and cleanup

1. Comment on the issue, from a template, not free text from the model: result (PASS or FAIL), prefix, rounds used of 3, time used of 30 min, OCE channel and revision and image digests (`versions.json`), Envoy, OpenShell and HyperShell versions (see gap below), table of step timings, list of fixes with a PR link, delete result, link to the run.
2. Failure: add the failed step, the scrubbed error lines, and the last cause the fixer gave.
3. Redaction pass over everything before it is posted or uploaded: mask every secret value exactly (`::add-mask::` and a literal replace), plus regex for JWTs (`eyJ...`), `client_secret=`, `Bearer ...`, `password`. Do not upload raw logs as artifacts. Check that `report-*.md` never holds the console admin password (test T5).
4. Delete: `CONFIRM=yes install-oce.sh delete fs<n>` in `if: always()`. Then verify with `install-oce.sh list` that the prefix is gone, including the Keycloak client. If delete fails, comment "LEFTOVER: fs<n>" and add the label `agent/needs-cleanup`. A nightly sweep job lists `fs*` installs older than 3 hours and deletes them.
5. Gap: `HYPERSHELL_REPO` and `GITOPS_REPO` are not available in CI. The report loses the OpenShell pin and HyperShell release. Fix: let the script read the OpenShell version from the gateway reply, and fetch the HyperShell release lock through a read-only token (Open question 6).

## File layout (in `openshift-online/hypershell-oce`)

```
.github/
  workflows/oce-test.yml          plan (gate) + run job + nightly sweep
  workflows/checks.yml            shellcheck, bash 3.2 syntax, gitleaks, ascii-hyphen check
  ISSUE_TEMPLATE/oce-test.yml     the trigger form
  CODEOWNERS
.fullsend/
  config.yaml                     registers oce-fixer
  harness/oce-fixer.yaml          image, providers, timeout_minutes: 10, schema
  agents/oce-fixer.md             prompt: diagnose, minimal patch, write finding
  policies/base.yaml              copied from hypershell
  profiles/ providers/            vertex + github + egress profile (copied, renamed)
  schemas/oce-fixer-result.schema.json
skills/oce-install-test/SKILL.md  how the test works, how to read results, when to stop
knowledge/gotchas.md              one line per finding
knowledge/findings/*.md           one file per finding
scripts/oce/install-oce.sh        vendored
scripts/oce/keycloak.sh           vendored
scripts/oce/VENDORED_FROM         source repo and commit
scripts/run-oce-test.sh           controller: parse inputs, loop, caps, cleanup
scripts/redact.sh                 scrubber for logs, comments, PR bodies
scripts/guard-patch.sh            patch allowlist and deny patterns
scripts/render-report.sh          issue comment from state.json and versions.json
scripts/make-kubeconfig.sh        secrets -> kubeconfig, 0600
docs/setup-credentials.md         step-by-step setup (below)
docs/plan-fullsend-agent.md       this plan
tests/                            fake-install tests (T1-T4)
```

## Credentials and setup (step by step)

Where stored: GitHub environment `oce-test` in `hypershell-oce` (deployment branch rule: `main` only; no reviewers, so runs are automatic). Secrets are never in repo files. Variables hold non-secret values.

### C1. oce-test cluster access (secrets `OCE_TEST_API_URL`, `OCE_TEST_CA`, `OCE_TEST_TOKEN`)

1. Sign in to `oce-test` as admin: `ibmcloud ks cluster config --cluster oce-test --admin` with a private `KUBECONFIG`.
2. Create the account and the long-lived token:
   `kubectl create namespace fs-agent`, `kubectl -n fs-agent create serviceaccount fs-agent`,
   `kubectl create clusterrolebinding fs-agent --clusterrole=cluster-admin --serviceaccount=fs-agent:fs-agent`, then a Secret of type `kubernetes.io/service-account-token` bound to that account.
3. Read the token and CA from the Secret. Read the API URL from the kubeconfig. Store the three values as environment secrets (`gh secret set --env oce-test`). Do not paste them in chat.
4. Least privilege: cluster-admin is needed by the script. It is acceptable only because the cluster is throwaway. Rotate every 90 days: delete and recreate the token Secret.
5. Alternative if the API is not public: a self-hosted runner inside the IBM network (Open question 1).

### C2. hyp1 gateway service account (secret `OCE_GATEWAY_SA_JSON`)

1. This is the file the script reads as `SA_FILE` (`~/.config/hypershell/oce-test-sa.json`). It already exists on your machine.
2. Check its scope: role `openshell-admin` on gateway `oce-test` only, no other gateway.
3. Store the file content as the secret. The controller writes it to a 0600 file in `$RUNNER_TEMP`.
4. hyp1 rule: creating a new service account is a hyp1 write. Only you do it (`hsctl create serviceAccount`, with `HYPERSHELL_CONFIG` set to a private file, check the URL first). Prefer to reuse the existing one.
5. Rotate when `oce-test` is rebuilt or every 90 days.

### C3. Keycloak service account (secrets `KEYCLOAK_ADMIN_CLIENT_ID`, `KEYCLOAK_ADMIN_CLIENT_SECRET`; variables `KEYCLOAK_URL`, `KEYCLOAK_REALM`)

1. On your machine run `./keycloak.sh admin-credentials` (reads the Keycloak bootstrap admin through the group in the script). It prints export lines. Do not log them.
2. Run `./keycloak.sh service-account`. It creates `oce-tooling` with `manage-clients` and `view-users` on the realm, and prints its id and secret.
3. Store id and secret as environment secrets. Store URL and realm as variables.
4. Least privilege: `manage-clients` covers the whole realm. Mitigate with a dedicated realm for OCE tests (Open question 3). The script only deletes the client named for its prefix. The controller adds a check for the same.
5. Rotate every 90 days. Unset the person's admin credentials after step 2.

### C4. EnMaaS model key (secret `ENMAAS_API_KEY`)

1. Ask the EnMaaS owners for a key just for tests. Ask for a spend or quota limit and the one model the script uses (`AGENT_MODEL`).
2. Store as the secret. The controller writes it to a 0600 file and sets `ENMAAS_API_KEY_FILE`.
3. Rotate every 90 days, or when the quota alarm fires.

### C5. GitHub identity for the agent (secrets `OCE_AGENT_APP_ID`, `OCE_AGENT_APP_KEY`; maybe `OCE_SOURCE_TOKEN`)

1. Create a GitHub App `hypershell-oce-agent` in the org (or your account). Permissions: Issues write, Pull requests write, Contents write, Metadata read. Nothing else. No org permissions. Install it on `hypershell-oce` only.
2. Why an App and not `GITHUB_TOKEN`: PRs created by `GITHUB_TOKEN` do not start the checks workflow. An App token does.
3. Generate a private key, store the key and the App id as environment secrets.
4. The workflow mints a short-lived installation token for each run (1 hour).
5. OCE source access: `script images` needs a checkout of the OCE source at the image revision. If that repo is private, add a fine-grained token with Contents read on that one repo as `OCE_SOURCE_TOKEN`. If it is public, skip this. Check which one it is.
6. Repo settings to set: branch protection on `main` (PR, review, checks), the labels `agent/oce-test`, `agent/needs-cleanup`, `agent/blocked`, `agent/reviewable-code`, environment `oce-test`.

### C6. Model access for the fixer (fullsend and Vertex)

Option A (recommended, same as HyperShell): reuse the hosted pattern. Needs three trust additions for the new repo, all in private deployment repos, all for you to approve:

1. Keycloak on hyp0: allow the GitHub OIDC subject `repo:openshift-online/hypershell-oce:environment:oce-test` in the `ci-federation` flow (IdP mapper and client scope).
2. AWS: a role that trusts that subject and can read only the secret path used for this repo (App key).
3. Vertex: the gateway-side service-account key is already refresh material on hyp0. Confirm the project quota and add a budget alert.
   Cost: a disposable hyp0 gateway per run, even though only the failure path needs the model. Avoid by creating the gateway lazily on the first failure.

Option B (simpler, new): GitHub OIDC to Google Workload Identity Federation, then `CLAUDE_CODE_USE_VERTEX=1`. Needs a GCP project owner to create the pool and a service account with only `aiplatform.user`. No gateway needed. It is not "fullsend" in the strict sense.

Option C (fastest to try): an `ANTHROPIC_API_KEY` secret with a workspace spend limit. Least aligned with the platform. Use only for the first spike.

Variables for A: `FULLSEND_AWS_ROLE_ARN`, `FULLSEND_AWS_SECRET_PREFIX`, `FULLSEND_API_URL`, `FULLSEND_KEYCLOAK_URL`, `FULLSEND_VERTEX_PROJECT_ID`. Copy the names from `fullsend.yml`.

### C7. Credential summary

| Name | Kind | Where | Scope | Rotation |
|------|------|-------|-------|----------|
| OCE_TEST_API_URL, OCE_TEST_CA, OCE_TEST_TOKEN | secret | env `oce-test` | cluster-admin on oce-test only | 90 d |
| OCE_GATEWAY_SA_JSON | secret | env `oce-test` | openshell-admin on gateway oce-test | 90 d |
| KEYCLOAK_ADMIN_CLIENT_ID / _SECRET | secret | env `oce-test` | manage-clients, view-users on one realm | 90 d |
| ENMAAS_API_KEY | secret | env `oce-test` | test model, quota capped | 90 d |
| OCE_AGENT_APP_ID / _KEY | secret | env `oce-test` | issues, PRs, contents on hypershell-oce | on leak |
| OCE_SOURCE_TOKEN (if private) | secret | env `oce-test` | contents read on the OCE repo | 90 d |
| Vertex path (C6) | role/trust | AWS, Keycloak, GCP | fixer inference only | per policy |
| KEYCLOAK_URL, KEYCLOAK_REALM, FULLSEND_* | variable | env or repo | not secret | - |

The secrets reach the run only through the controller's files in `$RUNNER_TEMP`. The fixer sandbox gets none of them.

## Risks and mitigations

| Risk | Mitigation |
|------|------------|
| Secret appears in an issue comment, PR or log | Controller runs the install, not the model. Exact-value and regex scrubber on every output. No raw log artifacts. Gitleaks on PRs. Test T5 plants a canary secret and fails the build if it shows. |
| Prompt injection through the issue body or install logs | Body never goes to the model. Logs are scrubbed and passed as data. Model has no network to `oce-test` or Keycloak. Patch guard and path allowlist. A human reviews every PR. |
| Agent edits scripts unsafely (weakens delete guard, widens scope) | Allowlist, deny patterns, diff cap, CODEOWNERS review, guard scripts and workflow are outside the allowlist. |
| Runaway cost or runaway time | 3 rounds, 30 minutes, workflow 60 minute hard stop, fixer 10 minutes per call, model budget alert, kill switch variable, one run at a time. |
| Leftover installs fill oce-test (12 volumes per node limit) | Always-delete step, verify step, nightly sweep of `fs*` older than 3 hours. |
| Wrong cluster or wrong prefix deleted | Context check in the script, `^fs[0-9]+$` prefix guard in the controller, the kube token only works on `oce-test`. |
| Someone without rights triggers it | Gate requires a human labeler with write permission, re-checked at start. Private repo. |
| Keycloak realm blast radius | Dedicated realm (Open question 3). Delete only the prefix client. |
| `latest` image is broken for reasons the script cannot fix | The fixer must be allowed to say "not a script problem" (`confidence`, `cause: upstream`). The run then reports FAIL with that cause. It does not loop. |
| Vendored copy drifts from `oce-tests` | `VENDORED_FROM` file and a manual sync note. See Open question 2. |

## Test plan

Build and test in this order. T1-T4 need no cluster.

1. T1: Gate. Unit tests for the plan job with fake events: label by a bot, label by a read-only user, closed issue, missing label, valid case.
2. T2: Input validation. Hostile values in the form (`; rm -rf`, long strings, bad email) are rejected.
3. T3: Controller with a fake `install-oce.sh` (stub that fails at step N, then passes after a patch). Check: round counter stops at 3, the clock stops at 30 minutes (use a short fake deadline), cleanup runs on pass, fail and timeout.
4. T4: Patch guard. Each deny pattern has a failing sample. Allowed patch passes.
5. T5: Secret canary. Run the whole flow on a stub with a planted fake secret in env and log. It must not appear in the comment, the PR body, or any artifact.
6. T6: Real run, dry mode: controller with `install-oce.sh images` and `render` only (no cluster writes). Check versions in the report.
7. T7: Real run on `oce-test` with a good script. Expect PASS in the first round, report posted, prefix gone (`list`), Keycloak client gone.
8. T8: Real run with a planted bug (for example a wrong step name in a branch copy). Expect: fail, fixer patch, PASS in round 2, PR opened with a finding, install deleted.
9. T9: A bug the fixer cannot fix. Expect: stops after 3 rounds or 30 minutes, report FAIL, install deleted.
10. T10: Kill the run mid-install. The nightly sweep removes the leftover.
11. T11: Authorization in real GitHub: a read-only collaborator applies the label. Nothing runs.

## Rollout order

1. Create the repo content: layout, vendored scripts, controller, guards, tests T1-T5. No secrets yet.
2. Settings: branch protection, labels, environment, GitHub App (C5).
3. Cluster and Keycloak and EnMaaS secrets (C1-C4). Run T6, T7 with the fixer off (`OCE_FIXER_ENABLED=false`).
4. Fixer path (C6) with Option C for a spike, then A or B. Run T8-T10.
5. Turn on the nightly sweep. Document in `docs/setup-credentials.md`.
6. Write the first finding from the real runs. Merge the first learning PR by hand.

## Open questions for the user

1. Is the `oce-test` API server reachable from GitHub-hosted runners (public endpoint)? If not, do we use a self-hosted runner inside IBM, or run the controller inside a fullsend sandbox?
2. After vendoring, where is the source of truth for the scripts: `hypershell-oce`, with `rh-amarin/oce-tests` as a mirror, or the other way round?
3. Can we use a dedicated Keycloak realm for OCE tests, so `manage-clients` is not on the main realm?
4. Fixer model path: A (hosted fullsend and Vertex on hyp0), B (Workload Identity Federation), or C (API key for a spike)? A needs changes in the private deployment repos.
5. Does the 30-minute cap include the install itself? A clean run may take 15-20 minutes, which leaves little room for retries. Raise the cap or accept that round 2 often cannot finish.
6. Do you want the OpenShell pin and HyperShell release in the report? That needs a read-only token for the HyperShell and gitops repos, or a change in the script to read them from the gateway.
7. Is the OCE source repo public or private? Are `ghcr.io/openclaw/...` images pullable anonymously?
8. Who are the human reviewers (CODEOWNERS) for scripts and knowledge PRs?
9. Should a comment command `/oce-test` also work, or the label only?
10. Prefix `fs<issue>` and the label name `agent/oce-test` - OK, or do you want other names?
