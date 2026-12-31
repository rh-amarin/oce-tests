# How the native OCE compatibility test runs

GitHub Actions starts a trusted OpenShell sandbox (D). Its scripts launch installer B through a short-lived CLI Job. On a clean run,
**OCE uses its own EnMaaS credential source for model calls**. A separate
repair agent runs only after an eligible installation or verification failure and safe cleanup.

## Start a test

Open an OCE test issue in `rh-amarin/oce-tests`. Choose an image channel
or an OCE commit. Leave both blank for `latest`. A human with write access
or higher applies **`oce/native`**. Use only one trigger label.
`agent/oce-test` selects the independent Fullsend path.

The [authorization gate](../scripts/gate.py) checks the latest label grant,
the writer's current access and the issue state. The protected job runs
on `main` in the `oce-test` environment. GitHub queues one installation
at a time on the shared cluster. The runner reads the actual OpenShell
server version from the temporary HyperShell gateway.

## Follow the execution lanes

Read from top to bottom. Blue terminals mark scripts, teal arrows show
service calls and purple boxes mark remote model inference. Solid arrows
carry requests and dashed arrows carry replies. A, B, C and D identify
separate OpenShell sandboxes. **A clean run goes from D to B and back to D for testing C and skips A.**

[![Swimlanes showing the GitHub runner launching trusted sandbox D, which starts installer B, optional repair in A, and independent verification of OCE agent C](native-swimlanes.svg)](native-swimlanes.svg)

[Open the full-size diagram](native-swimlanes.svg)

## Who can do what?

| Execution environment | Identity and permissions | Actions |
| --- | --- | --- |
| GitHub-hosted Ubuntu VM | Per-job `GITHUB_TOKEN` reads repository data and writes issue status. Protected environment credentials give trusted scripts OpenShift and Keycloak access. | Check authorization, bootstrap D, recover cleanup records, verify final deletion and publish results. |
| HyperShell control plane | CI Trust exchanges GitHub OIDC for short-lived `oce-fixer` tokens. A separate OCE platform account gets admin access on the test gateway only. | Provision two isolated gateways and let OCE create sandbox C. The shared gateway stays in place. |
| OpenShell D · trusted scripts | Protected checkout, OpenShift, Keycloak, OCE gateway account and EnMaaS credentials. Read-only GitHub App token. No model provider. | Run the compatibility loop, prepare each installation, request A and B, validate edits, commit candidates and independently test C. |
| OpenShift · temporary CLI Job | A short-lived test gateway token and either a scoped installer token or a temporary repair relay token. No mounted Kubernetes service account. | Invoke the OpenShell CLI for one launch, return its result and exit. |
| OpenShell B · installer | A scoped Kubernetes service account behind an OpenShell provider. No Secret reads or pod exec. | Check the installer hash and run `install-oce.sh` against the test namespaces. |
| OpenShell A · repair | A temporary relay token, no automatic providers, and network access only to the repair relay's Responses endpoint. | Send the public candidate installer, failed stage and category to EnMaaS. Propose a single-line edit or stop. |
| OpenShell C · OCE test agent | OCE's model connection, backed by a static EnMaaS credential source. | Answer two real prompts. The trusted sandbox D decides whether they pass. |
| IBM Cloud OpenShift | OCE workloads run in test namespaces. Only during repair, a temporary Python proxy pod runs in its own `oce-relay-…` namespace with the upstream EnMaaS key. | Run OCE and forward only repair requests through the proxy. |
| EnMaaS | OCE connects directly. A connects via the repair proxy. | Generate OCE replies and, only on the repair path, diagnose a failed installation. |
| GitHub reporting App | A repository-scoped token can write issues, contents and PRs. A separate token reads branch protection. | Report on the issue, publish a verified result and request a protected merge when eligible. |

## Where does the coordination script run?

The [launcher](../scripts/trusted-launch.sh) creates a separate, temporary
gateway for D. Only the CI owner controls this gateway. OCE has admin rights
on the other gateway, where B, A and C run. D starts from the pinned image
with automatic providers disabled. Its [entrypoint](../scripts/trusted-entrypoint.sh)
waits for the upload, validates the manifest and starts D automatically.
The runner uploads a Git bundle of the
protected revision, the GitHub CLI and an explicit set of credentials over OpenShell.
It keeps GitHub OIDC and reporting tokens on the VM.

The [trusted job](../scripts/trusted-job.sh) checks out the expected SHA,
checks cluster access, and runs
[run-compatibility.sh](../scripts/run-compatibility.sh). D runs ordinary scripts.
It never sources the proposed installer. B is the only sandbox that executes
a candidate. D runs the original verification code from the protected checkout.

### How does D start A and B?

The direct sandbox API call from D to the test gateway failed in
[the network preflight](https://github.com/rh-amarin/oce-tests/actions/runs/52964256833).
D can reach OpenShift, so its [launch script](../scripts/gateway_job.py) creates
a temporary Job for each launch. Actions never handles installer or repair
requests. The [Job](../scripts/gateway-client.sh) runs the OpenShell CLI with
a short-lived gateway token that D renews while the Job is active. Its network
policy permits DNS and the test gateway. The Job has no GitHub token, upstream
model key, cluster login or platform account secret.

For installation D prepares the restricted Kubernetes identity. The Job
configures the gateway provider with that token, launches B and removes the
provider. For repair D supplies the relay token and fixed diagnosis. The Job
launches A without providers. D reads the bounded result from the container
termination message and deletes the temporary namespace by UID. D checks
the proposal against the original script before committing any change.

### Who calls GitHub?

Before each install or repair, D calls the GitHub API directly. It checks the
existing label, its grant event, the writer's current role, issue state and
closed result PRs. No second human approval is requested. The runner supplies
a repository-only GitHub App token with read access to issues, pull requests
and metadata. D requests a replacement before a check if the token is over
40 minutes old. Only the runner has the signing key and publication tokens.
An unavailable gate stops the attempt.

### How does evidence return?

During the run the runner collects only selected progress and recovery
files, including the Keycloak client ID and repair namespace identity. At the end
it checks the issue, run, prefix, base, candidate, challenge and execution status.
For an edit it imports Git objects without checking out the candidate and checks
ancestry and changed paths. The [transfer code](../scripts/trusted_control.py)
excludes raw logs and credentials from the evidence snapshot. A transport failure blocks publication.
There is no fallback to running the native test on the VM.

## Which component holds the EnMaaS key?

**OCE uses the real key.** After installer B exits, the trusted sandbox D checks
the running API and worker image pins. It then uses the protected environment's
`ENMAAS_API_KEY` to create a static credential source through the
[OCE API](../install-oce.sh). The connection template permits POST requests
to EnMaaS Responses and Chat Completions. This tests OCE's own model
integration on every native run, including repaired candidates and validation
fixtures. D never forwards the key to the installer sandbox.

**The repair agent gets temporary access.** Only repair sandbox A uses the
[proxy](../scripts/oce_inference_proxy.py) shown in the Relay lane. The proxy
holds the upstream key and accepts a temporary token from A. The sandbox
policy permits only Responses requests. The runner resolves the public model addresses for the relay network policy. D validates the addresses before using them. The [trusted script](../scripts/oce_relay.py)
sets a one-hour deadline. The proxy limits calls to 100 per process and four
in flight. D tears it down before retesting.

Deleting the repair proxy invalidates access through its token. It does
not revoke the real key stored in OCE. If cleanup is uncertain, investigate
the remaining installation and rotate the key if exposure is suspected.
The Fullsend path keeps its existing proxy configuration.

## How verification cycles back to installation

The [controller](../scripts/run-compatibility.sh) uses one repair loop for
both stages. A clean run goes **02 → 04 → 05**. An eligible verification
failure goes **04 → 03 → 02 → 04**.

| Evidence | Decision |
| --- | --- |
| 02 · Installer fails at a known step with category `missing-resource`, `template` or `unknown` | Allow investigation in A. |
| 04 · The live model configuration differs from the direct EnMaaS contract | Stop before creating the credential and allow repair. |
| 04 · A recognized provisioning or deployment configuration code, or a successful turn with the wrong readiness or challenge text | Send a fixed diagnostic code to A. Omit raw replies, logs and keys. |
| Credential errors, image integrity failures, timeouts, missing evidence, network or permission failures | Stop and report. Never infer a script fix from these alone. |

The [step 04 checks](../scripts/native_verification.py) run on the trusted
sandbox D. Only a verified step 02 success for the current SHA can enter this
path. A cannot edit the agent, challenge or verification stages. If the
evidence does not establish an installer defect, A should stop.

After verified cleanup, D rechecks approval directly on GitHub and starts A
only if another attempt remains. The [repair agent](../scripts/native_agent.py)
can suggest one literal replacement. D checks the patch, applies
it in a separate worktree, checks shell syntax and commits it before testing.
A fresh B runs that exact candidate with pinned OCE images. There are at most
three installation attempts, with 45 minutes for each sandbox execution,
eight minutes per repair sandbox and 180 minutes for D inside a 185-minute launch step.

## What counts as a pass?

The [trusted verifier](../scripts/install-fullsend.sh) creates an OCE agent,
checks its readiness reply for `OCE_READY`, verifies deployments and sends a
fresh random challenge. The second reply must match exactly. Despite its
historical filename, the verifier uses OpenShell directly.

D records the challenge hash and the **tested candidate SHA**.
Actions deletes the trusted gateway, revokes temporary access and verifies deletion of the installation, relay and test gateway. Uncertain cleanup blocks publication. The issue
receives a sanitized report even when no PR is eligible.

| Outcome | Publication |
| --- | --- |
| Clean pass | One result PR updates [the results index](../results/index.json). Its result commit is distinct from the tested SHA and any later merge commit. |
| Verified installer fix | The same PR includes the tested installer change. A human must review it. |
| Failure, uncertain cleanup or validation fixture | Issue report only. No automatic merge. |

For a results-only PR, the [merge gate](../scripts/merge-passing-result.sh)
requires `OCE_AUTO_MERGE=true`, current authorization, unchanged base and
head, verified candidate ancestry, successful cleanup, required checks and
branch protection. A blocked PR remains open.

## Exercise the verification loop

Select **verification** under **Planted test bug**, then have a human writer
apply `oce/native`. A local-only candidate uses a mistyped model API path.
Step 02 must install it successfully. Step 04 reads the deployed installation
configuration and rejects the mismatch before OCE receives the key.

D requires verified cleanup and an agent edit that restores
`install-oce.sh` byte for byte. It commits the edit, runs step 02 again
in a fresh sandbox, and repeats all step 04 checks. The issue shows both
candidate SHAs, the failure code and the fresh challenge hash. Validation
cannot publish or merge a PR. The fixture file never modifies the installer
on main.

## Earlier examples

The examples below tested the original failure-only repair change in [#90](https://github.com/rh-amarin/oce-tests/pull/90),
before the direct OCE credential change.

- [Direct installation · issue #91](https://github.com/rh-amarin/oce-tests/issues/91)
  uses the default latest release. Look for one attempt, a challenge hash and
  no repair phase.
- [Controlled failure · issue #92](https://github.com/rh-amarin/oce-tests/issues/92)
  sets **Planted test bug** to `yes`. The former runner implementation applied the fixture to a
  local candidate only. Look for a failed render stage followed by a repaired
  candidate and a fresh challenge. This mode cannot publish a PR.
