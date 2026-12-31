# How the native OCE compatibility test runs

The GitHub Actions runner starts the installer directly. On a clean run,
**the first model call comes from the OCE agent under test**. A separate
repair agent runs only if the installer fails and the runner can safely retry.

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
carry requests and dashed arrows carry replies. A, B and C identify
separate OpenShell sandboxes. **A clean run goes from B to C and skips A.**

[![Swimlanes showing the GitHub runner launching installer B directly, optional repair in A, and independent verification of OCE agent C](native-swimlanes.svg)](native-swimlanes.svg)

[Open the full-size diagram](native-swimlanes.svg)

## Who can do what?

| Execution environment | Identity and permissions | Actions |
| --- | --- | --- |
| GitHub-hosted Ubuntu VM | Per-job `GITHUB_TOKEN` reads repository data and writes issue status. Protected environment credentials give trusted scripts OpenShift and Keycloak access. | Authorize, prepare resources, select the candidate, verify the result and clean up. |
| HyperShell control plane | CI Trust exchanges GitHub OIDC for short-lived `oce-fixer` tokens. A separate OCE platform account gets admin access on the temporary gateway. | Provision the run gateway and let OCE create sandbox C. The shared gateway stays in place. |
| OpenShell B · installer | A scoped Kubernetes service account behind an OpenShell provider. No Secret reads or pod exec. | Check the installer hash and run `install-oce.sh` against the test namespaces. |
| OpenShell A · repair | A temporary relay token, no automatic providers, and network access only to the repair relay's Responses endpoint. | Send the public candidate installer, failed stage and category to EnMaaS. Propose a single-line edit or stop. |
| OpenShell C · OCE test agent | The deployed agent's model connection and namespace. | Answer two real prompts. The trusted runner decides whether they pass. |
| IBM Cloud OpenShift | OCE workloads run in test namespaces. A temporary Python relay pod runs in its own `oce-relay-…` namespace with the upstream EnMaaS key. | Forward authorized requests to EnMaaS. Preparing this relay does not call the model. |
| EnMaaS | Remote model service accessed through the relay. | Generate OCE replies and, only on the repair path, diagnose a failed installation. |
| GitHub reporting App | A repository-scoped token can write issues, contents and PRs. A separate token reads branch protection. | Report on the issue, publish a verified result and request a protected merge when eligible. |

## Why give each run its own inference proxy?

The goal is to **grant temporary model access without sharing the long-lived
EnMaaS API key with either agent**. The box called *Relay* in the diagram is
the [inference proxy](../scripts/oce_inference_proxy.py). It runs as a Python
pod in a separate OpenShift namespace. It authenticates calls with a temporary
token, uses the shared key upstream and returns the model response.

The [runner](../scripts/oce_relay.py) gives each proxy a one-hour deadline.
The proxy allows only the Responses and Chat Completions endpoints, with
a limit of 100 requests per process and four in flight at once. The repair
sandbox policy further restricts A to Responses. Removing the proxy ends
access through that token without rotating the shared key. The installer
in B needs no model access.

## When does repair run?

The [controller](../scripts/run-compatibility.sh) requires a confirmed
installer failure at a known step. Eligible categories are `missing-resource`,
`template` and `unknown`. Permission, network, timeout and unverified setup
failures do not trigger native repair.

After verified cleanup, the runner rechecks authorization and starts A
only if another attempt remains. The [repair agent](../scripts/native_agent.py)
can suggest one literal replacement. The runner checks the patch, applies
it in a separate worktree, checks shell syntax and commits it before testing.
A fresh B runs that exact candidate with pinned OCE images. There are at most
three installation attempts, with 45 minutes for each sandbox execution,
eight minutes per repair sandbox and 185 minutes for the controller.

## What counts as a pass?

The [trusted verifier](../scripts/install-fullsend.sh) creates an OCE agent,
checks its readiness reply for `OCE_READY`, verifies deployments and sends a
fresh random challenge. The second reply must match exactly. Despite its
historical filename, the verifier uses OpenShell directly.

The runner records the challenge hash and the **tested candidate SHA**.
It revokes temporary access and verifies deletion of the installation,
relay and run gateway. Uncertain cleanup blocks publication. The issue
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

## Reproduce the two paths

- [Direct installation · issue #91](https://github.com/rh-amarin/oce-tests/issues/91)
  uses the default latest release. Look for one attempt, a challenge hash and
  no repair phase.
- [Controlled failure · issue #92](https://github.com/rh-amarin/oce-tests/issues/92)
  sets **Planted test bug** to `yes`. The runner applies the fixture to a
  local candidate only. Look for a failed render stage followed by a repaired
  candidate and a fresh challenge. This mode cannot publish a PR.
