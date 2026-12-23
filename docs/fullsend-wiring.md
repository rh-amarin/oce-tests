# OCE compatibility workflow

This repository tests an OCE version against the OpenShell gateway supplied by
HyperShell. A maintainer opens the OCE test issue form and adds `agent/oce-test`.
The label must be applied by a human with repository write access. The issue can
select an OCE channel or commit; otherwise the workflow tests the latest channel.

```mermaid
flowchart TD
  I[Issue and authorization label] --> G[GitHub Actions authorization gate]
  G --> Q[Queue: one cluster test at a time]
  Q --> S[Isolated installer on a separate test gateway]
  S --> V[Trusted verifier: deploy OCE agent and run a fresh challenge]
  S -->|Confirmed installer failure| F[Fullsend oce-fixer on the shared oce-tests gateway]
  V -->|Confirmed deployment failure| F
  F -->|Guarded installer patch| S
  F -->|No safe patch| R[Sanitized issue report]
  V -->|Pass, fail, or inconclusive| C[Revoke access and verify cleanup]
  C --> R
  C --> P[One result PR for the issue]
  P -->|Pass and all protected gates pass| M[Merge result PR]
  P -->|Failure, uncertainty, or gate failure| D[Keep draft for review]
```

GitHub Actions is the orchestrator and queue. The installer receives a
short-lived, restricted Kubernetes identity; the verifier and cleanup use the
protected runner. The fixer receives sanitized diagnostics and an installer copy,
not installation credentials. It can propose a patch, but a fresh attempt must
verify it. There are at most three attempts. The `oce-tests` Fullsend gateway is
reused and retained; the workflow creates a separate OpenShell gateway for each
OCE test and requests its deletion afterward. The cluster remains in place.

The shared gateway is pinned by ID. If it is absent, unhealthy, ambiguous, or
does not match the configured ID, the workflow stops for reconciliation; it
does not currently create a replacement automatically.

The issue holds progress and the sanitized report. The draft result PR holds the
latest result for that issue in `results/index.json`. A proposed installer fix
is a separate candidate commit created before its test; the result commit adds
the index entry. A failed or unverified fix is linked from the report and is
not merged. Once a result PR has merged, open a new issue for a later test.

Automatic merge requires `OCE_AUTO_MERGE=true`, a passing agent challenge,
verified cleanup, the exact tested candidate and result head, continued issue
authorization, and the configured protected `main` checks. It fails closed if
branch protection cannot be read. `OCE_WORKFLOW_V2=true` enables the issue
trigger. See [credential and branch protection setup](setup-credentials.md).

Fullsend's managed Triage agent is a separate issue-opened workflow. It does not
replace the deterministic authorization gate or the OCE fixer. Its Vertex
credentials must be configured separately using Fullsend's supported workload
identity setup; the protected OCE gateway key is not exposed to that workflow.
See [Fullsend's setup documentation](https://fullsend.sh/docs/guides/getting-started/).
