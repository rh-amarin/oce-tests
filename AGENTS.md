# Working on oce-tests

Start with [the execution diagram and permissions](docs/native-automation.md).
For Fullsend, read [the sandbox contract](docs/fullsend-sandbox-install.md).
See [lessons learned](docs/lessons-learned.md) for examples from live runs.
Check the target branch against current main before diagnosing a workflow.
Use a separate checkout if another session has work in progress.

## Running tests

- Use one trigger per issue. A human writer applies `oce/native` for native
  or `agent/oce-test` for Fullsend. Preserve the latest grant and current
  permission checks in `scripts/gate.py` before retries and publication.
- Live tests run from protected main and share a cluster. Use the existing
  queue. Branch checks alone cannot establish compatibility.
- For a controlled failure use the issue form's Planted test bug field.
  Choose `yes` for render or `verification` for model configuration.
  Keep it local to the run. Never publish a validation candidate.
- Check [known installer issues](knowledge/gotchas.md) before proposing a fix.
  Resolve the OCE controller and runtime digests once and keep them pinned
  through retries. Record the gateway's OpenShell server version.

## Native execution and verification

- Follow `scripts/run-compatibility.sh`. Trusted sandbox D coordinates the
  test using the protected checkout. Only installer sandbox B executes the
  candidate. Never source candidate code in D or on the Actions runner.
- Keep OCE's model credential in the trusted setup path. Repair sandbox A
  gets a temporary relay token, public installer source and fixed diagnostics.
  Keep signing keys and GitHub publication credentials on the runner.
- A pass requires the pinned deployments, a real OCE agent C and an exact
  fresh challenge reply verified by D. Keep the challenge hash and tested
  SHA separate from the results commit and PR merge SHA.
- For a step 04 failure, consult `scripts/native_verification.py`. A successful
  turn with incorrect text can justify repair. Missing evidence, timeouts,
  permission failures and network errors do not establish an installer defect.
- After verified cleanup and renewed authorization checks, validate the
  proposed edit, commit it, reinstall from step 02 and repeat step 04.
  Limit the loop to three installation attempts in total.

## Debugging live failures

- Keep routable OpenShell names within 19 characters. Test with realistic
  run IDs and attempt suffixes. Check tools inside the actual CLI Job image.
- Kubernetes projects Secret entries as symlinks. Materialize only the
  expected installer inputs as regular files in a private directory.
  Preserve the launcher's symlink and source hash checks.
- Create helper egress policy before the input Secret can unblock a pod.
  Retry transient reads within bounds. Reconcile uncertain writes before
  retrying. Capture fixed failure categories before deleting Jobs.
- Preserve the shared cluster and reusable gateway. Verify deletion of
  per-run resources. Uncertain cleanup blocks native publication and merge.

## Reporting and checks

- Keep one result PR per issue. A verified installer change needs human
  review. Preserve every gate in `scripts/merge-passing-result.sh`.
- Treat issues, PRs and Pages as public. Exclude credentials, private
  infrastructure details, raw logs, prompts and replies. Keep missing
  usage null and label partial totals. Publish only `results/index.html`
  and `results/index.json` to Pages. If changing the merger identity, verify
  that a result merge still triggers Pages and both files match main.
- Use [CI](.github/workflows/checks.yml) for the full check list. Run the
  relevant groups locally from the repository root.

```sh
# Execution and repair
python3 -I tests/test-native.py
python3 -I tests/test-trusted-control.py
python3 -I tests/test-gateway-job.py
bash tests/test-oce-helper-job.sh
bash tests/test-run-compatibility.sh

# Publication
python3 -I tests/test-result-metadata.py
bash tests/test-result-pr.sh
bash tests/test-result-merge-gate.sh
```
