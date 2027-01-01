# What made OCE compatibility testing work

For practical guidance and local test commands, see [AGENTS.md](../AGENTS.md).

## What counts as evidence

1. **The installer can succeed while the product is broken.** A bad model API path passed installation. Step 04 caught the mismatch before credential creation. The repair had to survive a clean reinstall, a deployment check and a fresh agent challenge. [Verification fixture #102](https://github.com/rh-amarin/oce-tests/issues/102)
2. **The best clean run skips the repair model.** A script starts installation directly. The OCE agent still uses real inference for readiness and the random challenge. Only a diagnosed installer problem invokes the repair agent. [Native execution diagram](native-automation.md)
3. **A passing merge SHA can identify the wrong code.** Issue #115 tested installer revision `3412692`. The report commit was `9540312` and the merge was `c51788e`. Preserve the exact tested SHA, resolved OCE image pair and actual OpenShell server version to reproduce a result. [Result PR #116](https://github.com/rh-amarin/oce-tests/pull/116)
4. **Cleanup can erase the only useful diagnosis.** A helper returned empty output and a parser failed. By the time the Job had gone, the underlying error could no longer be proved. Record a bounded failure category before deletion. [Helper contract](fullsend-sandbox-install.md)

## Why deployment details mattered

5. **Network reachability decided the architecture.** Trusted sandbox D could reach OpenShift but the direct gateway API preflight failed. A temporary OpenShift Job launches A or B through the CLI. This let coordination stay in D without routing every launch through Actions. [Preflight run](https://github.com/rh-amarin/oce-tests/actions/runs/52964256833) · [PR #109](https://github.com/rh-amarin/oce-tests/pull/109)
6. **A Secret can act as a start signal.** When a required Secret appeared the helper pod could start, even if egress policy was still being created. Creating policy first removed the ordering race. Policy propagation can still take time. Reads can retry, while replaying an uncertain write can duplicate an action. [PR #39](https://github.com/rh-amarin/oce-tests/pull/39)
7. **Correct security checks exposed packaging differences.** Projected Secret files were symlinks, which the installer correctly rejected. Copying expected public inputs into regular files preserved the guard. The minimal CLI image also needed OpenSSL for source hashes. [PR #111](https://github.com/rh-amarin/oce-tests/pull/111) · [PR #112](https://github.com/rh-amarin/oce-tests/pull/112)
8. **A realistic run ID belongs in the tests.** The routing limit was 19 characters. Names that worked with short fixture IDs failed on real runs. [PR #88](https://github.com/rh-amarin/oce-tests/pull/88)
9. **Credential redaction and delegation solve different problems.** OCE exercises its real credential source. The repair agent can call only the approved model endpoint through temporary access. Deleting its relay ends that access but does not revoke the key stored by OCE. [Credential paths](native-automation.md)

## Reading the dashboard

10. **The denominator matters.** The dashboard shows the latest published record per issue. Unpublished failures and deliberate validation runs are absent. Issue #115 took 19m 57s for the test step and 18m 20s for the installation attempt. No token counters or price came back. A missing cost cannot establish free inference. [Issue #115](https://github.com/rh-amarin/oce-tests/issues/115) · [Dashboard](https://rh-amarin.github.io/oce-tests/)

11. **The merge identity is part of dashboard delivery.** The GitHub App merges eligible results. Pages watches relevant pushes to main and stages just the HTML and JSON. The first deployment matched both files byte for byte. It was triggered by the workflow PR, so confirm the next automated result merge separately. [Pages PR #117](https://github.com/rh-amarin/oce-tests/pull/117) · [Deployment](https://github.com/rh-amarin/oce-tests/actions/runs/53118281254)
