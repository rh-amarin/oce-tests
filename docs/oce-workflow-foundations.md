# OCE workflow foundations

These modules are a starting point for the planned Fullsend compatibility
workflow. They are not wired into the production workflow and do not authorize
or run tests, create PRs, or merge changes.

`scripts/oce_request.py` normalizes a compatibility-test issue and validates a
label-event snapshot against a fresh issue, complete event history and the
labeling person's current permissions. The caller must fetch these inputs from
GitHub and fail closed on API errors. The webhook does not include an issue-event
ID, so matching currently requires an exact timestamp and actor match to one
latest active label event. GitHub webhook and event timestamps must be verified
against real deliveries before integration; failure to match rejects the request.
A material request change requires a new grant. The contract accepts only an
OCE channel; legacy install-retention, planted-bug and configuration overrides
are rejected if selected.

`scripts/oce_journal.py` supplies SQLite transaction primitives for unique
issue/grant admission and an atomic maximum of three scenario reservations. A
reservation is committed before launch and is never refunded. Direct transition
into testing is forbidden. `preparing` must pass through cleanup if interrupted.

SQLite alone is not a distributed queue, a durable GitHub Actions backend, a
worker lease or fencing mechanism. Do not deploy the journal on an ephemeral
runner or a filesystem without reliable SQLite locks. The service adapters, independently protected verifier, gateway credential
lifecycle, publication controller and authenticated merge gate remain to be
implemented or connected. The existing
workflow is unchanged and must not be used to run agent-generated candidates
with privileged credentials.

Run the local tests with `python3 -I tests/test_oce_workflow.py`.

## Additional components under development

- `oce_verifier.py` sends a fresh challenge through a trusted transport and
  checks the returned run ID, terminal status and challenge response. It emits
  only bounded evidence. The transport must be implemented in protected code;
  the module must not be pointed at sandbox files or a candidate-supplied
  command. Agent creation, image verification and protected task transport are
  not yet integrated.
- `oce_ref_store.py` offers append-only compare-and-swap updates to a dedicated
  Git branch. `oce_coordinator.py` uses it for ordered admission, exclusive
  ownership, launch reservations and gateway creation intent. The Git branch
  must be pre-provisioned and protected against unauthorized writers and force
  updates. Git history retains every value: do not store credentials, raw logs,
  or other sensitive material. The backend provides persistence and optimistic
  concurrency, not external worker fencing, broker authorization or automatic
  recovery from uncertain execution. The disabled admission workflow can write
  to it only after the journal is provisioned.
- `oce_gateway.py` selects a verified `oce-tests` gateway and requires a durable
  creation reservation before issuing a single create. HyperShell gateway names
  are not unique, so creation cannot rely on name uniqueness. A timed-out create
  must be reconciled before another is attempted. This module requires a trusted
  HyperShell adapter and verified lease/fencing, which are not yet implemented.
- `oce_merge_gate.py` compares the proposed merge tree to the tested source and
  restricts failure PRs to an index-only diff. It requires the caller to have
  already authenticated the evidence and independently checked authorization,
  required checks, issue/PR linkage, head/base freshness and index contents. It
  is not an independent GitHub App, signature validator or a complete merge gate.

These components do not deploy, trigger tests or request auto-merge. Do not
interpret their unit tests as proof that the live workflow is safe.

`oce_candidate.py` validates immutable candidate Git trees: a candidate must
be based on the selected commit and change only the regular `install-oce.sh`
file without changing its mode. This is a path and identity check, not a
sandbox, patch safety proof, or verifier.

`.github/workflows/oce-intake-shadow.yml` connects the new read-only intake to
GitHub label events only when `OCE_WORKFLOW_SHADOW=true`. It reads the live
issue, full label-event history and granting actor's current permissions. It
never launches a test, records a grant, creates a PR or writes an issue. The
legacy workflow remains active. A shadow test issue must also carry
`agent/oce-test-manual-only` before the trigger label, or the legacy workflow
will start an installation. The installed Fullsend workflows may independently
respond to issue events; review their routing before creating a test issue.
The event-to-history timestamp assumption remains unverified for real webhook
deliveries. A local check against issue 35 used a synthetic snapshot and live
GitHub API reads; it did not validate an actual webhook event.

The worktree's `install-fullsend.sh` now runs a second, fresh challenge via the
runner-owned checkout after agent creation and before it reports a pass. The
challenge checks the expected namespace and agent and does not print the raw
reply. The hosted runner stages its operator helpers from a pinned, reviewed
snapshot in `scripts/trusted-oce`; release-specific helper code is staged only
inside the restricted installer sandbox. The verifier still depends on the OCE
runtime under test and has not been exercised on the live cluster.

A candidate can be validated and materialized into a separate checkout with
`oce_candidate.py`. The optional candidate path in the launcher deliberately
stops after materialization. The current Fullsend installer agent can modify
its writable checkout before launching the script, so it cannot establish that
the tested source matches the candidate. The deterministic sandbox executor is implemented but not connected to this
launcher. Independent result verification, termination reconciliation and
credential fencing must be established before enabling candidate execution.

The worktree includes a disabled `OCE request admission` Actions job. It can
record a validated label event in an already-provisioned protected Git journal;
it does not launch a worker. It requires `OCE_WORKFLOW_ADMIT=true` and
`OCE_TEST_ENABLED=false`, so it must not be enabled as a production cutover:
the latter also disables the legacy nightly sweep. The journal branch, trusted
writer restrictions, external worker fencing, protected result publication,
and reconciliation are prerequisites that have not been provisioned.

`oce_executor.py` implements the intended deterministic OpenShell invocation
behind a protected caller. It uses a separate execution gateway, validates a
pinned installer digest and images, and treats uncertain creation or deletion
as blocking. Its tests use a fake OpenShell client. It is not connected to the
live launcher: the known OCE configuration/egress path that could expose a
seeded secret and the full runtime-image verification still need to be closed
before running agent-generated code against the cluster.

The draft-PR building blocks can create a pending commit, update the fixed
issue branch using a Git lease, and reconcile one PR with the expected App
identity and run marker. They are not wired into a controller. Final result
publication builds a new commit from the tested candidate, removing the pending
file; the merge-tree check requires an authenticated journal and trusted
GitHub-side gate that do not yet exist. GitHub auto-merge is currently disabled
in the repository. No setting should be enabled until the gates and privileges
have been configured and tested together.

The draft explicitly sets an empty GitHub tracker target allowlist so Fullsend
triage cannot create prerequisite issues in other repositories. Fullsend's
v0.59 triage and configuration documentation describe different defaults for
an omitted tracker, so do not assume the live default branch has this explicit
restriction. Creating an issue also dispatches the existing triage workflow.
The reusable review currently cannot start because its repository-level Vertex
Workload Identity Federation credentials are not configured.

The read-only `HsctlReadClient` was validated against one healthy, existing
`oce-tests` gateway. Its view is permission-filtered and it does not prove that
the GitHub Actions identity can access that gateway, create one if absent, or
fence another worker. The `oce-fixer` CI identity now has gateway-admin access after explicit user
approval. An isolated GitHub Actions OIDC exchange was attempted against a temporary
`openshell-user` trust restricted to the draft branch and workflow. The broker
returned HTTP 502 on all five attempts; the trust was removed and its removal
verified. The actual worker has not been exercised. The caller must establish
the remaining properties separately.

The `intake_probe` dispatch option on the draft `oce-test.yml` runs only a
read-only check against an existing issue. It reconstructs a synthetic label
event from GitHub history and cannot validate the original webhook or exercise
the test worker. On the draft branch, issue 35 passed this probe in Actions run
51077047903, with gate, installation and sweep jobs skipped.

`oce_gate_controller.py` combines live grant revalidation, app-bound check
results, a journal-bound Actions run and the exact Git merge parents and tree.
It is not a deployed GitHub App and cannot prevent a base, head, authorization
or check change after assessment: enforced branch protection and a protected
merge controller remain necessary. The controller verifier checks the actual
Kubernetes controller container image ID in addition to the deployment pin;
an independent runtime adapter now checks the OpenShell Sandbox, its spoke
Sandbox resource and running pod image against the same OCE agent challenge.
For a multi-platform image it accepts only a platform digest bound to the
pinned OCI index by a verified registry response. This adapter has local tests
but is not yet wired or exercised against a live agent.

The sandbox secret-staging path no longer seeds the unused long-lived EnMaaS
key or copies the cluster ingress wildcard private key. It creates a per-run
backend certificate and uses an OpenShift re-encrypt Route. An isolated live
cluster probe verified the router-to-backend TLS path and its temporary
namespace was deleted. This does not resolve the remaining risk from the
long-lived gateway credential or prove the complete OCE installation.

`oce_ephemeral_identity.py` reserves a credential intent in the journal before
creating a two-hour `openshell-admin` account on the separately pinned,
disposable test gateway. OCE requires this role to create its own workspace and
manage workspace providers; the adapter refuses the shared Fullsend gateway. Cleanup cannot release the owner until revocation is confirmed; an
unknown result requires reconciliation. A live probe created, validated,
revoked and confirmed absence of such an account on a disposable gateway,
then deleted that gateway. The worker attempt lifecycle now requires this adapter to record an active
credential before execution and a revoked credential before releasing its
lock. The non-secret account subject is retained in the journal so its default
workspace membership can be reconciled if gateway cleanup is interrupted.
HyperShell does not automatically remove that membership when the account is
deleted; the disposable test gateway and its namespaces must also be removed. The worker resolution adapter now selects and records a verified reusable
Fullsend gateway before creating a separate runtime gateway and pinning registry
inputs. Creation of a missing shared gateway still requires trusted global
visibility and a concrete creation client. Production GitHub Actions credential
setup and the remaining execution adapters are not yet connected. Other long-lived credentials
must still be isolated from candidate-influenced cluster configuration.

The draft includes a per-attempt inference relay in a separate, runner-owned
namespace. It accepts a temporary bearer for two fixed model endpoints and
adds the upstream key only inside the relay. The relay has bounded request and
response sizes, concurrent connections, lifetime and a process-local call
budget; upstream URLs and redirects are not configurable. Its network policy is
created before the pod, and cleanup uses the Kubernetes namespace UID as a
delete precondition. A live probe with fake keys verified route readiness,
unauthenticated rejection and UID-bound cleanup. The worker requires active
credential and relay journal records before executing and retains its lock on
uncertain cleanup. OCE model configuration can target the validated relay host.
The real upstream key, model turn, complete worker adapters and automatic merge
have not yet been exercised end to end.

The immutable resolver was exercised against the public latest OCE release and
the observed version of the existing Fullsend gateway. It resolved matching
controller/runtime source revisions and digest-pinned Envoy and PostgreSQL
images. This was read-only and did not verify an OCE install. The worker now
requires a separately recorded runtime gateway matching its manifest. Its
cleanup adapter requires an accepted gateway deletion and a read-only,
TLS-verified kubeconfig for the selected HyperShell spoke to confirm that the
gateway and workspace namespaces are gone; that mapping has not been configured
in GitHub Actions. Sandbox preparation no longer changes cluster node labels,
and safe cleanup avoids removing shared Envoy resources or node labels.

A bounded gRPC exec adapter can distinguish an explicit remote installer exit
from an interrupted transport. Only the former can enter the fix-and-retest
path; the existing CLI adapter still treats nonzero exits as inconclusive. The
gRPC adapter is covered by local protocol and subprocess tests but has not yet
been wired into an Actions worker or verified against a live gateway.

The worker journals only the confirmed, allowlisted failing stage, allowing
the fixer bridge to recover that diagnostic without raw logs. Candidate Git objects are reserved, published to an attempt-specific ref with
an absence lease, and read back before retesting. An uncertain push retains the
run lock until reconciled. The candidate-ref adapter and ref protection still
need deployment and restart recovery wiring in GitHub Actions. The fixer bridge accepts the stage and fixed manifest fields. It supplies the existing `oce-fixer` Fullsend agent with
protected Git files, validates the resulting installer-only patch, and creates
a candidate commit separate from the result commit. Local worker integration
tests exercise failure, candidate creation and retest with mocked external
services; the Fullsend agent and its shared-gateway login have not run through
this bridge in GitHub Actions.

When no candidate passes, the proposal component can validate the last tested
installer-only commit and confirm its attempt-specific ref before linking it
from the issue report. The result PR contains only the baseline result. These
components are not yet deployed as a controller.

The protected issue reporter verifies the App-authored merged PR, exact merge
parents, result tree and journal-derived index before rendering a report. It
reserves one comment intent and reconciles an uncertain write by reading the
issue, without retrying a create. This adapter is tested locally but is not yet
enabled or tested against a live issue. A GitHub Actions entry point and
merged-PR/manual workflow are present but require an explicit repository flag,
the legacy workflow to be disabled, and the protected journal and App setup.

The protected worker verification bridge binds the current journal ownership,
candidate and active attempt to separately authenticated installation-cluster
and gateway-spoke observations. It combines deployment image checks, a fresh
OCE agent turn and runtime pod evidence. Its post-install and OCE transport
callbacks, cluster credentials and production worker wiring are not yet
configured or tested end to end.
