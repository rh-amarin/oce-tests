# Plan: automated e2e tests of OCE releases on the HyperShell OpenShell

Status: plan only. Nothing applied. After approval this text is copied to
`docs/plans/oce-release-testing/plan.md` (uncommitted).

## Context

OpenClaw Enterprise (OCE) runs agent sandboxes on an OpenShell gateway.
HyperShell deploys OpenShell and follows its releases closely.
Nobody tests OCE against that exact OpenShell version today.
The user wants a repeatable test: OCE on its own cluster `oce-test`,
sandboxes on a HyperShell gateway on hyp1.
It runs when a new OCE release, OpenShell pin or HyperShell release appears.

Facts checked on 2026-12-15 (read-only):

- Gitops PR #4204 (pod-label allowance on the hyp1 controller) is merged on `origin/main`. Applied to hyp1: not checked.
- HyperShell PR #1444 is merged. Whether hyp1's control-plane image includes it: not checked.
- HyperShell pins OpenShell in `OPENSHELL_VERSION` (`OPENSHELL_TAG`, read by the Makefile).
- The deployed HyperShell version is `versions/hypershell-release-lock.json` in the gitops repo (a release bundle tag plus digest).
- OCE has no git tags. Its release is a manual workflow, `Release OCE` (`release-oce.yml`), that publishes images and a chart. Version source is the workflow's destination check, not a tag. See open question 1.
- OCE's own CI already has a scheduled `full-integration.yml` (every 15 min) and `qa-advisory.yml`. They do not use HyperShell.
- The HyperShell release gate is `TestMatrix` (spec E2E-CORE-30). Only hyp0 runs it. Short mode, no kube access.

## 1. Goal and "pass"

Goal: tell us within hours whether a given OCE release works on the OpenShell that HyperShell runs.

One run tests one version triple: OCE version, OpenShell tag, HyperShell release.

Pass means all of these, in order. Each is a test case.

1. **Sandbox create and start.** OCE creates a sandbox for a test agent. The sandbox pod reaches Ready on the hyp1 gateway.
2. **Enrollment callback.** The sandbox calls OCE on the public hostname. OCE shows the workspace node as enrolled.
3. **Agent reachability.** OCE reaches the agent through the gateway host `<sandbox>--<svc>.gw-<ns>...`. A simple request returns the agent's reply.
4. **Credentials and network policy.** A credential is injected and the agent can use it. A call to a host outside the policy is blocked. A call to an allowed host works.
5. **Stop, restart, delete.** Sandbox stop, start and delete work. No pods or namespaces are left behind.
6. **OpenShell upgrade under a running OCE** (later milestone). With a sandbox running, HyperShell moves the gateway to a new OpenShell pin. The sandbox survives or is recreated as the spec says, and cases 2 and 3 pass again. The gateway generation gate decides when this happens (memory: gateway-upgrade-generation-gate).

Out of scope: OCE's own unit and integration tests (OCE CI owns them), load tests, UI tests.

## 2. Finish the manual setup first

Order matters. Each row lists owner and whether the user must approve.
hyp1 is shared stage: every write there needs approval.

| # | Step | Blocker or risk | Owner | Approval |
|---|------|-----------------|-------|----------|
| 1 | Check #4204 is applied on hyp1 (controller env has `GATEWAY_ALLOWED_POD_LABELS`) and the control-plane image includes #1444 (gateway cert has `*.openshell.localhost`). Read-only. | hyp1 hub app was OutOfSync and Degraded earlier. Look at why. | HyperShell / deployment repo | No (read-only) |
| 2 | Re-render the `oce-test` gateway if it was created before #4204 or #1444 landed. | A running gateway reads labels only at startup. | HyperShell | Yes (hyp1 write) |
| 3 | Create the `oce` gateway service account, role `openshell-admin`, on gateway `oce-test`. | Not tried. Likely works (different Keycloak call than #3804). | HyperShell (user runs `hsctl`) | Yes |
| 4 | Install OCE on `oce-test`: Postgres, OIDC secret, gateway CA bundle, chart `deploy/helm/openclaw-enterprise`. Follow `deploy/oce-kind/` and `docs/runbooks/oce-gateway.md`. | The kind recipe has OCE and gateway in one cluster. Two clusters is new. | OCE install (us) | No (own cluster) |
| 5 | Make OCE callbacks public: DNS name, public load balancer, public certificate, `gatewayRouting.private.hostname`, `endpointPort: 443`, `remoteNodeCidrs` = hyp1 egress addresses. | Needs DNS in the infra zone. Credential-proxy path not traced. | OCE install + deployment repo (DNS) | Yes for DNS |
| 6 | Point OCE's gateway endpoint at `gw-<ns>.hyp1-hub.infra.hypershell.app:443`. Confirm one exposed service returns the `gw-<ns>` host. | Not verified live. | OCE install | No |
| 7 | ~~NetworkPolicies on `hypc-ibm-01`~~ **Dropped (2026-12-16).** OCE's policy helper links pods inside ONE cluster. With OCE on `oce-test` and the gateway on hyp1, the links are public HTTPS calls, so no Kubernetes policy on `hypc-ibm-01` is needed. What is needed is on `oce-test` only: egress from OCE's per-Agent gateway pods to the hyp1 gateway address, and ingress for the callback route from hyp1's egress address. | No hyp1 write. Our own policy set replaces the helper's cross-cluster edges. | us (script) | No |
| 8 | Give OCE's Envoy proxy pods the `nonroot-v2` SCC. | Fixed uid. Needs a binding per service account. | OCE install | No |
| 9 | Put the manual security-group rule (outbound 443) into terraform. | Today it is hand-made and can be lost on rebuild. | Deployment repo | Yes |
| 10 | Run one manual end-to-end by hand: create agent, start sandbox, chat. This is the baseline the tests automate. | | us | No |

Findings to file as issues once seen: any step that needed a patch outside the repos.

## 3. Triggers and versions

The version triple, and where to read each part:

| Part | Where it is learned | How to detect a change |
|------|---------------------|------------------------|
| OCE | Release OCE workflow output: image tag and chart version in the OCE registry | Poll the OCE registry and releases once an hour. Fall back to `workflow_dispatch` with a given tag. |
| OpenShell | `OPENSHELL_VERSION` in HyperShell `main`; and the tag the hyp1 gateway actually runs (read from its Deployment) | A change to that file on `main`, or a different tag on the live gateway. |
| HyperShell | `versions/hypershell-release-lock.json` in the gitops repo for hyp1 (bundle tag, digest) | A new commit to that file, or a change seen on hyp1. |

Rules:

1. Test what hyp1 actually runs, not what `main` says. Read the live values at the start of each run.
2. Pin OCE by chart version and image digest, never `latest`.
3. Write the triple into a `versions.json` at the start of every run. Attach it to the run result.
4. A run is triggered by any of the three parts changing, plus one nightly run so a quiet week is still covered.
5. One run at a time (the cluster and gateway are shared). Later triggers queue and collapse into one run with the newest versions.

## 4. Where it runs

Recommendation: a scheduled and manually-dispatchable GitHub Actions workflow, in the HyperShell repo, on a runner that can reach `oce-test` and hyp1.
Reason: the HyperShell e2e (`tests/e2e/`, Go) already knows hsctl, tokens and gateways. OCE tests are black-box (API calls and a sandbox check), so they fit there.

Open choice: runner. Hosted runners cannot reach a private ROKS API. Options are an in-cluster runner on `oce-test` (recommended; it already has hyp1 reachability), or a short-lived Tekton/CronJob on `oce-test`. See question 3.

Run steps:

1. Resolve and record the version triple.
2. Install or upgrade OCE on `oce-test` with `helm upgrade --install` to the pinned chart and digests. The values file lives in the repo (no secrets). Same command first time and every time.
3. Wait for OCE Ready. Run the case list from section 1.
4. Clean up: delete the test agent and sandboxes. Leave OCE installed between runs (faster, cheaper). Once a week, do a clean reinstall in a fresh namespace to prove the install path.
5. Always run cleanup, also on failure. Name every test object `oce-e2e-<runid>` so a janitor can delete leftovers older than a day.

Test data: one synthetic agent, one synthetic user, a fake credential that only works against a local stub endpoint. No real model keys in the first slices (agent replies from a stub or a cheap model).

Secrets: kept in the cluster Secret store and CI secrets, never in the repo or logs. Needed: OCE database password, `oce` service-account client secret, optional model key. The service account is gateway-scoped and `openshell-admin`. Rotate with the gateway.

Cost of the extra cluster: `oce-test` is 3 workers (bxf.4x16) plus a Postgres. Get the monthly figure from the IBM catalog (memory: ibm-roks-pricing-catalog) and put it in the plan before approval. Cheaper options to propose: scale workers to 0 outside run windows, or share an existing cluster later. See question 4.

## 5. Reporting

- Result per run: a table of cases, pass or fail, with the version triple, run link and logs of the failed case. Keep 30 days of history in the workflow artifacts.
- Flakes: a failed case retries once. A pass on retry is marked "flaky" and counted. A case that is flaky three times in a week gets an issue. Never retry the whole run silently.
- Fail classification: infra (cluster, DNS, quota) versus product. Infra failures are shown separately so they do not look like OCE regressions.
- Who is told: a Slack message for a failed run and a recovery, to the HyperShell channel; an issue in the OCE repo only when the same case fails on two runs with different HyperShell/OpenShell versions but one OCE version (points at OCE). Name the channel in question 5.
- A status line (last run, triple, result) lands in the repo README of the plan folder.

## 6. Milestones

| M | What | Done when |
|---|------|-----------|
| M0 | Section 2 steps 1-10 done by hand | Manual chat with an agent in a hyp1 sandbox works |
| M1 (first slice) | One script, run by hand from a laptop: record triple, install pinned OCE, run cases 1-3, clean up | Script exits 0 against `oce-test`; triple file produced |
| M2 | Same script as a manually triggered workflow on the in-cluster runner | Green run in CI with an artifact |
| M3 | Triggers: nightly plus version-change detection and queueing | A new OCE release starts a run by itself |
| M4 | Cases 4 and 5 (credentials, policy, cleanup, janitor) | Policy block and allow both proven |
| M5 | Reporting: Slack, flake tracking, history | A forced failure reaches the channel |
| M6 | Case 6: OpenShell upgrade under a running OCE | A bump is applied in a test window and re-checked |
| M7 | Weekly clean reinstall; cost trim | Cluster sleeps outside windows |

M1 is small enough to land soon after M0 and proves the whole chain once.

## Verification of this plan

- Re-check each "not checked" fact in section 2 step 1 read-only before M0.
- M0 and M1 are themselves the first end-to-end proof.

## Open questions for the user

1. How should we learn about an OCE release? OCE has no git tags. Options: poll the registry, watch the Release OCE workflow, or ask the OCE team for a tag or webhook.
2. May the OCE repo be told of failures (issues), or only our channel?
3. Which runner: in-cluster on `oce-test` (recommended), or something else you already have?
4. Cost: keep `oce-test` always on, or scale to zero between runs?
5. Which Slack channel or list gets failure notices?
6. Where should the scripts and workflow live: the HyperShell repo (recommended), the gitops repo, or a new repo?
7. May the NetworkPolicies be added to gitops (needs deployment-repo owners), or run by hand each time?
8. Real model key in tests, or stub only?

## Progress log

### 2026-12-16: setup steps 1 and 2 checked (read-only)

- Step 1 passed. The live hyp1 controller (`hyp1/hypershell-controller`) has `GATEWAY_ALLOWED_POD_LABELS`. Its image is `hypershell-control-plane-main@sha256:394733be...`.
- The `oce-test` gateway certificate (namespace `openshell-<gw-hash>`) carries `*.openshell.localhost`, so #1444 is in effect there.
- The gateway config already lists `allowed_pod_labels = ["openclaw.dev/*", "app.kubernetes.io/name", "app.kubernetes.io/managed-by"]`.
- Step 2 is not needed: no re-render.
- The gateway runs OpenShell `odh-openshell-gateway:v0.1.11-rhaiv.1`. This is the first value for the version triple.
- Next: step 3 (create the `oce` service account on hyp1). It is a hyp1 write, so it waits for approval.

### 2026-12-16: setup step 3 done

- Service account `oce` (role `openshell-admin`, 90 d expiry) created on gateway `oce-test` by the user. No 403: the #3804 problem does not hit this path.
- Credential bundle: `~/.config/hypershell/oce-test-sa.json` (mode 0600). Never print it.
- Gateway `deployed_bundle` (control-plane `sha256:7b80e5ca...`) differs from the live hyp1 controller image (`sha256:394733be...`). The run must record the gateway's own values.

### 2026-12-16: setup step 4 done, with `install-oce.sh`

- Script: `docs/plans/oce-release-testing/install-oce.sh` (stages `images`, `postgres`, `render`, `install`, `route`, `status`, `uninstall oce|postgres|all`, `all`).
- Proven on `oce-test`: `uninstall all`, then `all`, then `install` (CONFIRM=yes) gives a healthy OCE. Helm succeeded, initialization job complete, API ready, OCE's Envoy Gateway `Programmed=True`. From the API pod, Keycloak (200) and the hyp1 gateway (404, routed) are reachable.
- OCE under test: `latest` channel, revision `e4d5307a` (images built 2026-12-10), controller and runtime pinned by digest in `versions.json`.
- Traps found, all fixed in the script (OpenShift and macOS):
  1. OCE pods use uid/fsGroup 1000: bind SCC `nonroot-v2` to the OCE namespace group.
  2. Postgres image needs `runAsUser: 999` set explicitly.
  3. OCE's NetworkPolicies allow DNS to `kube-system` only; OpenShift DNS is in `openshell-dns` port 5353. A DNS policy is needed in `oce-system` and `envoy-gateway-system`.
  4. macOS openssl signs with SHA-1 and writes EC keys with explicit parameters; Node rejects both. Use RSA and `-sha256`.
  5. This OCE revision has no `prepare-bootstrap-volume` helper; `occ` creates the bootstrap Secret.
  6. `providerHarness` must be removed for a remote gateway (the OCE schema rejects the address-only form).
- Not done yet: public callback host (step 5), gateway-side NetworkPolicies on `hypc-ibm-01` (step 7), worker start, tenant RoleBindings, first Agent, manual end-to-end (step 10). Steps 5 and 7 need approval.

### 2026-12-16: worker started, default Namespace ready

- New script stages: `worker` (pins the Envoy proxy addresses, upgrades the release, starts the worker), `tenant` (RoleBindings in the backing namespace `oce-<hash>`), `api` (owner API calls through OCE's own helper).
- The default Namespace stays `provisioning` (NAMESPACE_INCOMPLETE) until `tenant` has run. After that it is `ready`.
- The OCE Compute driver creates the backing namespace and the per-Agent gateway pods on `oce-test`. Only the Harness sandbox goes to OpenShell on hyp1.
- No OpenShell call has been made yet. The first sandbox create is the first real proof of the hyp1 link.
- Agent not created. Blocked on (1) a model credential (OpenAI key or Codex login) and (2) approval to write NetworkPolicies on `hypc-ibm-01` (gateway namespace; OCE's `service-policies.py` renders them).

### 2026-12-16: correction to setup step 7 (NetworkPolicies on hypc-ibm-01)

Step 7 came from the kind recipe, where OCE and the gateway share one cluster. It does not carry over.

- `service-policies.py` (OCE) only renders rules between pods it can see in ONE cluster: `oce-system`, `envoy-gateway-system`, the tenant namespace and the OpenShell gateway namespace. It reads those with kubectl from a single kubeconfig.
- With OCE on `oce-test` and the gateway on hyp1, the gateway-namespace rules have nothing to attach to on `oce-test`. Running the script against hyp1 would be wrong too.
- OCE reaches the gateway over the public route, so the in-cluster "allow oce-system to the gateway" rule is not needed.
- Rules for OCE's own pods on `oce-test` (agent gateway, Envoy proxy, API) do still apply there. OCE installs most of them itself.
- What sandboxes on hyp1 may do on the network is set by OpenShell policy on the gateway, not by these rules.
- Open: the helper `wait_deployment` calls `deployment_network`, which runs `service-policies.py` and will fail on a two-cluster layout. The agent stage must skip or adapt it.
- No write on `hypc-ibm-01` is needed for now. Setup step 7 is removed from the approval list until a real blocker shows up.

### 2026-12-16: EnMaaS as the model provider

- Fullsend on hyp0 uses Claude on Google Vertex (service account `fullsend-hosted-vertex@hypershell-976970`, via an OpenShell `google-vertex-ai` provider). OCE cannot use that: it accepts only an `openai` or `codex-pat` Source, or a custom OpenAI-compatible endpoint.
- OCE has no OpenCode harness. Its dedicated harnesses are Codex (Responses API) and OpenClaw (Responses or Chat Completions).
- EnMaaS (`https://api.enmaas.devshift.net/v1`) works for that. The key in `~/credentials/enmaas-api-key` returned 200 on `/v1/models`, `/v1/chat/completions` and `/v1/responses` (hosted DeepSeek). Models seen include `gpt-6-luna`, `gpt-5.6-luna`, `gpt-5.4`, and hosted `rits/...` models. Hosted vLLM models reject Codex's custom grammar tools, so use a `gpt-*` model for Codex.
- Stage `model` of `install-oce.sh` does it on `oce-test`: sets `modelProvider` (openai-responses, EnMaaS URL) in the Installation, creates a Static Connection Template for `POST /v1/responses` and `/v1/chat/completions`, and a static Source `oce-test-enmaas` (ready). The key is never printed or saved in a response file.
- OCE's request helper only allows `/namespaces/...`; Template creation is `POST /connection-templates`, so the script uses a copy of the helper that also accepts that path.

### 2026-12-16: rethink of setup step 7 (NetworkPolicies)

- Found by reading `service-policies.py`: every rule is a pod-to-pod edge inside one cluster. Five of them name the OpenShell namespace or its supervisors (management-from-controller, management-from-supervisors, private-route-from-supervisors, per-Agent gateway-management, management-from-agent). They make no sense when the gateway is on hyp1.
- The other edges stay valid, because they are all on `oce-test`: Envoy proxy to the Envoy controller (xDS), API to the private route, Envoy to each Agent gateway, DNS.
- Real traffic with the split topology:
  1. OCE API and worker -> hyp1 gateway: public gRPC on 443 (works today).
  2. Per-Agent OCE gateway pod (on `oce-test`) -> hyp1 gateway: public 443. Needs an egress rule on `oce-test`.
  3. Sandbox on hyp1 -> OCE callback: public 443 to the callback Route. The sandbox's own egress is OpenShell's sandbox policy (OCE writes it), not a Kubernetes policy. Source address is hyp1's NAT address `[redacted network address]` (public gateway `hypc-ibm-01-pgw`); it goes into `gatewayRouting.private.remoteNodeCidrs`.
  4. OCE -> agent through the gateway: public 443 to `<sandbox>--<svc>.gw-<ns>...`.
- Next: callback Route on the IBM ingress domain (setup step 5; no DNS request needed), `remoteNodeCidrs`, our own local policy set, then the Agent.

### 2026-12-16 - callback, local network policies, first Agent

- Callback: the IBM router wildcard certificate (and its private key) is copied into `oce-system` as
  `occ-private-listener-tls`. A passthrough Route in `envoy-gateway-system` sends `occ.<ingress domain>`
  to Envoy's private listener. Checked from a laptop: HTTP 404 with a trusted certificate.
  Sensitivity: the wildcard key now lives in a second namespace. Remove it with `uninstall oce`.
- Network policies: only local policies on `oce-test`. Nothing was written to hyp1.
- Remote gateway route: OCE needs `network.providerHarness` as a fixed peer
  (`address` = IP of the hyp1 gateway host, `port` 443). New stage `harness` sets it.
  Without it the deployment fails with "Harness endpoint requires an exact provider network route".
- OpenShift: agent gateway pods need SCC `nonroot-v2` in the tenant namespace. The `tenant` stage binds it.
- Result so far: the Agent gateway pod runs on `oce-test`, and OCE created a sandbox on the hyp1 gateway.
  The deployment then fails with `SandboxNetworkPolicyConflictError`. The most likely source is
  "Live Sandbox policy differs from its admitted baseline" (`drivers/sandbox/openshell/managed.ts`):
  the digest OCE stored at create time does not match the policy the hyp1 gateway now reports.
  Not yet confirmed. First compatibility finding for the OCE-on-OpenShell test.

### 2026-12-16 (later) - first compatibility findings, OCE on the hyp1 gateway

Found while getting the first Agent to answer. Each one is a candidate issue.

1. **Gateway adds filesystem paths on the first policy update (OpenShell 0.1.11-rhaiv.1).**
   A sandbox created with OCE's policy gets `/usr /lib /etc /var/log /proc /dev/urandom` (read-only) and
   `/dev/null` (read-write) added at policy version 2 or 3. OCE then fails with
   `SandboxNetworkPolicyConflictError` ("Live Sandbox policy differs from its admitted baseline").
   Workaround: set the full filesystem list in the Installation (`drivers.sandbox.configuration.policy.filesystem`),
   including OCE's own defaults (`/bin /app /opt/devtools`). Leaving those out makes the sandbox crash
   (Landlock denies `/app/skills`, "EACCES scandir /app/skills").
2. **Advertised sandbox URL uses port 8080; HyperShell publishes only 443.**
   `ListServices` returns `https://<ws>--<sandbox>.gw-<id>.<domain>:8080/`. The gateway's sandbox listener is on 443.
   OCE requires the URL port to equal `network.providerHarness.port` and dials it, so the agent gateway pod's
   WebSocket handshake times out. Workaround on `oce-test` only: a TCP forwarder (`bridge` stage) from :8080
   to the gateway's :443; OCE's `providerHarness` points at it. A real fix belongs in HyperShell (advertise the
   public port) or OpenShell.
3. OCE's per-Agent sandbox name derives from the Agent, so a redeploy of a failed Agent reuses the broken
   sandbox. Use a new Agent name (`AGENT_NAME`) after a failure. The old sandbox stays on hyp1 (STOPPED or
   ERROR); deleting it is a hyp1 write, so it is left for approval.
4. Envoy Gateway on `oce-test` runs the controller image tagged `latest`; the data plane image is OCE's
   pinned digest. The script can now replace the data plane image (`ENVOY_VERSION`, `ENVOY_IMAGE`).

Script additions: `bridge`, `harness`, `chat`, `report`, `run`; `OCE_PREFIX`, `OCE_COMMIT`,
`OCE_CONTROLLER_IMAGE`, `OCE_RUNTIME_IMAGE`.

5. **OCE watches the sandbox Pod through its own Kubernetes client (open, most likely the real blocker).**
   After the sandbox, the bridge, the callback and node pairing all work, deployment stays at
   `CREDENTIAL_ACTIVATION_PENDING` until the 15 minute limit. In OCE's Kubernetes Compute driver,
   `providerHarnessReady` and the workspace setup step list Pods and read a Secret in the sandbox namespace
   (`openshell-<id>-oce-<hash>`) with OCE's own client (`clients(namespace.plane)`). That namespace is on hyp1,
   not on `oce-test`, and the runtime diagnostics show `agent ... NO_POD`. OCE has a two-cluster mode
   (`executionCluster`: a kubeconfig, DNS selector and CIDR lists) meant for this. It would need a kubeconfig
   for the hyp1 cluster with read access to pods and secrets in the sandbox namespaces.
   Not confirmed by a log line: the worker reports only the code. Next step if the user agrees: design
   a limited hyp1 service account for OCE, or ask the OCE team if a gateway-only mode exists.
6. Older OCE commits cannot be tested here: before `e4d5307a` the chart has no
   `gatewayRouting.private.tlsMode` (no public callback certificate) and no `envoyImage`. The script now stops
   early with that message.

## 2026-12-16 later: results of the feature work and the mirror-Pod test

Script features tested on oce-test (prefix `t2`, own namespaces t2-system, t2-db, t2-bridge):
- Own namespaces by prefix (`OCE_PREFIX`): works. OCE's helper scripts hard-code `oce-system` and the Envoy Service name; the script now substitutes both.
- Pinned commit (`OCE_COMMIT`, e4d5307a): works. Older commits cannot be tested (chart lacks `tlsMode`); the script stops early.
- Newer Envoy (`ENVOY_VERSION=latest`, v1.40.2 digest): works; the new digest runs in the Envoy proxy Pods.
- `run` mode with per-step timing and a report in `reports/`: works for pass and fail.
- Install, worker, tenant, model, callback, bridge and harness steps pass. Only the `agent` step fails.

Mirror-Pod experiment (hypothesis from finding 5): a Pod in the tenant namespace with the agent, revision and
workload-role labels, Ready. Result: the Agent still stays at CREDENTIAL_ACTIVATION_PENDING (58+ deploy passes).
So the missing Pod is NOT the (only) cause. The Pod was removed again.
Next to read: `activateStagedHarness` / `prepareRevisionWorkloads` in drivers/compute/kubernetes/index.ts
(about lines 8900-9010) for what `observation.ready` needs.

## 2026-12-16 evening: why CREDENTIAL_ACTIVATION_PENDING (code reading plus live probes)

User approved deleting the old test sandboxes: 7 deleted on the hyp1 gateway (workspaces oce-3037b1a2d37892b and oce-b6f9a1f4d0cf857).

Corrections to finding 5:
- The Pod lookup (`providerHarnessPodsReady`) is NOT used. With provider-owned storage OCE asks the gateway
  (`observeHarness` must say "running"). The mirror Pod was therefore useless.
- OCE's own "Managed OpenShell requires one Gateway cluster" check applies only to its managed mode; we are not in it.

What is proven healthy for the stuck agent (rev_bc715b8b, sandbox oc-efcc3975193dba4a):
- Sandbox READY, policy v2 LOADED and active (credential policy for api.enmaas.devshift.net present).
- Node enrolled (Secret has enrolledRevisionId), agent gateway Deployment 1/1.
- A hand-made probe pod in t2-bridge, going through the bridge exactly like OCE, gets from Codex:
  initialize ok, configRequirements requirements=null, getAuthStatus authMethod=apikey, requiresOpenaiAuth=true.
  So the Codex status read works through the bridge. With requirePat=false that means "serving".

Where it stops: the sandbox log shows OCE's staged-harness exec every ~12 s until the node enrolls (15:08:24),
and no Codex "initialized" from OCE after that. So after enrollment each pass returns before the Codex status read
and the worker reports CREDENTIAL_ACTIVATION_PENDING. The worker logs nothing about which check returns.
Candidates, all in prepareRevisionWorkloads (drivers/compute/kubernetes/index.ts about 8420-8700):
configureCredentialDeployment, network policy match (`sameOpenShellPolicy`), credential injection status,
reconcileWorkspaceNodePolicy, gatewayReady, observeHarness.
Open: needs a debug build or a log line in OCE to name the check. Possible question for the OCE team:
does a remote (other-cluster) gateway work with Compute=Kubernetes at all?

## 2026-12-16 night: ROOT CAUSE of CREDENTIAL_ACTIVATION_PENDING

Found with a temporary debug build (patched index.ts and service-transport.ts mounted from ConfigMaps into the t2 worker; removed again).
- The stuck check is prepareRevisionWorkloads line "harness.state !== serving": OCE's Codex status read never opens its WebSocket
  (error before open, no Codex "initialized" in the sandbox log).
- Why: `serviceCodexReadinessStatus` / `serviceTarget` (backends/openshell/service-transport.ts) dials the gateway ENDPOINT
  (same host:port as gRPC) and sets TLS SNI = the endpoint host name. Only the HTTP Host header carries the service host.
- HyperShell's gateway routes by SNI: `gw-<id>.<domain>` goes to the gRPC listener, `*.gw-<id>.<domain>` to the sandbox listener.
  Dialing the endpoint with the endpoint's SNI cannot reach a sandbox service. Probe pods confirm: SNI = service host works (via the bridge),
  SNI = gateway host fails with or without Host rewriting.
- So a remote HyperShell gateway needs one endpoint that serves both: gRPC for gw-<id> and the sandbox services, selecting upstream SNI from the Host header.
- Candidate fix (test-only, on oce-test): a TLS-terminating proxy (Envoy/nginx) in the bridge namespace. Listener 443 with a cert for gw-<id>
  (trusted by OCE through its gateway CA bundle), route by Host: gw host -> upstream gw:443 (h2, SNI gw host); *.gw-... -> upstream 443 with SNI = Host (WebSocket allowed).
  Point OCE's gateway endpoint at that proxy. Also removes the :8080 problem (finding 2).
- Real fix options: OCE dials the service host (SNI) and uses the endpoint only for IP/port; or HyperShell serves services on the gw host. Worth filing with OCE.

## 2026-12-16 night: FIRST END-TO-END PASS with the OpenClaw harness

`AGENT_HARNESS=openclaw OCE_PREFIX=t2 AGENT_NAME=claw-4 ./install-oce.sh agent` deployed a dedicated OpenClaw Agent whose
sandbox runs on the hyp1 gateway, and the Agent answered "OCE_READY" (EnMaaS model).
- The OpenClaw harness skips the Codex status read, so the SNI problem (finding above) does not block it.
- Admission needs: provider id `openai` (model `openai/<id>`, the EnMaaS URL comes from the Installation modelProvider),
  `agentRuntime.id=openclaw`, and per model `contextWindow`, `maxTokens` and `cost` fields.
- Earlier failed tries: REVISION_UNSCHEDULABLE for 15 min because old test gateways used all memory on oce-test; delete old test Agents first.
- Codex harness remains blocked by the SNI mismatch (needs the TLS proxy or an OCE change).
- request.mts in the OCE snippets hides the error body; the t2 copy was patched to print it (local only).
Open: set AGENT_HARNESS default; run the full `run` mode with it; test the default prefix; test uninstall.

### 2026-12-16 evening: several installs side by side

- OpenClaw (`AGENT_HARNESS=openclaw`) is now the default. A fresh `run` on prefix `t2` passed (agent answered `OCE_READY`, 12 steps, about 11 minutes).
- Prefixes `t3` and `t4` were installed next to each other (and next to `t2` and the default `oce`) on `oce-test`. Both passed a full `run`.
- Bug fixed: the Envoy proxy pods appear some time after `install`. `operator_session` and the `worker` step now wait for them (`wait_envoy_ready`, 5 minutes) instead of failing.
- Bug fixed: a retried step no longer leaves the report on FAIL; only the latest attempt of each step counts.
- Bug fixed: `uninstall all` now removes the Helm-kept `oce-installation-secrets-<hash>` namespace of its own release (it searched for the wrong name before).
- `uninstall all` tested on `t3` and `t4`: namespaces, Postgres, bridge, routes, Helm release and local state all gone; `t2` and `oce` untouched.
- Admin email in tests: `hypershell-oce@example.com`.
- Another process was running `t2` runs at the same time (script copy under /private/tmp/claude-501); it was left alone.

### 2026-12-17: Keycloak client step

`install-oce.sh keycloak` creates one OIDC client per install (redirect URI = that install's console
callback) before `install`, keeps the secret in `$RUN_DIR/keycloak/` and in the Secret `occ-oidc-login`,
and `uninstall keycloak|all` deletes it. `run` includes the step when `KEYCLOAK_URL` is set.
Credentials are files, and neither is a Keycloak administrator: a realm initial access token
(`KEYCLOAK_INITIAL_ACCESS_TOKEN_FILE`), or a same-realm service client with only `manage-clients`
(`KEYCLOAK_SERVICE_CLIENT_ID` + `KEYCLOAK_SERVICE_CLIENT_SECRET_FILE`). Tested only against a local fake
Keycloak. Not done: turning OIDC sign-in on in OCE (needs the recovery administrator's user ID after install).

Helper: `keycloak.sh` has three commands: `token` creates an initial access token and prints only the token; `list` shows the clients install-oce.sh created and whether their install still exists; `delete <id>` removes one. Clients carry the attributes managed-by, oce-cluster, oce-prefix and oce-touched-epoch.

### 2026-12-17: install with single sign-on (prefix sso1)

`KEYCLOAK_URL=... KEYCLOAK_REALM=... KEYCLOAK_INITIAL_ACCESS_TOKEN=... OCE_PREFIX=sso1 ./install-oce.sh run` now also runs
`keycloak` (client), `console` (public HTTPS Route) and, last, `oidc`. The `oidc` step signs in as the local admin, reads
the user ID (OCE needs it as `auth.recoveryUserId`), and upgrades the release with `auth.oidc` enabled. Result on oce-test:
run PASS (agent answered), the console lists "Red Hat SSO", `POST /api/auth/providers/oidc/start` returns the Keycloak URL,
and Keycloak accepts the client and redirects to the Red Hat SSO broker. Not tested: a real browser login. A person also needs
an OCE account tied to their Keycloak `sub` (attach it, or set `auth.oidc.enrollment`).

### 2026-12-17: keycloak.sh service account, user lookup, pre-authorized SSO users

`keycloak.sh help` lists the commands. New: `admin-credentials` (admin user and password from IBM Secrets Manager, as export
lines), `service-account create|delete` (client `oce-tooling` with only `manage-clients` and `view-users`), `user <email> [--id]`
(the Keycloak subject OCE matches on). `install-oce.sh` now prefers that service account for the `keycloak` step
(`KEYCLOAK_ADMIN_CLIENT_ID` / `_SECRET`), and has `oidc-add <email>...` (find the subject, create the OCE account, attach it) and
`oidc-attach <subject> [user id]`. `run` takes `OCE_SSO_USERS="a@x b@y"` and pre-authorizes them after `oidc`.
Tested against local fakes and the real OCE console of `sso1`; not yet against the real Keycloak admin API.

Correction (same day, tested on the real Keycloak 26.6.10): the service account `oce-tooling` must live in the master realm,
get roles on the target realm through its `<realm>-realm` client, have "use refresh tokens for client credentials" on, and carry
the client scope `kc-admin-api`. Without that scope the admin API answers 401 although the token and roles look right.
`keycloak.sh whoami` shows the claims and what the admin API says. `keycloak.sh service-account create` sets all of this up.

### 2026-12-17: Agent UI on oce-test

`Open Agent UI` failed with a certificate error and then HTTP 503: the default host `agent-<hash>.agents.<domain>` has two labels
(the IBM wildcard covers one) and the chart creates no route. Fix: the Agent domain is the ingress domain itself (`console`
stage), and `agent-routes` creates one Route per Agent (`agent-status` shows whether each Agent's UI is available). OCE keeps the
Agent's browser origin in its configuration, so an Agent created before the domain change shows "Browser access is not
supported": create a new Agent. All installs on a cluster share one cookie scope: use one install's Agent UI at a time.
Confirmed working on `sso2` with a new Agent.
