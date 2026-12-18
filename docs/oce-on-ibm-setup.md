# OCE on IBM Cloud with sandboxes on hyp1: what is known

Written 2026-12-15 from a feasibility session. Not committed. Verify every fact before relying on it.
Full feasibility report: `docs/reviews/2026-12-15-oce-test-on-hyp1-feasibility.md` (same folder tree, uncommitted).

## Goal of the project

Test OpenClaw Enterprise (OCE) releases against the OpenShell version HyperShell deploys.
OCE runs on its own cluster. Its agent sandboxes run on a HyperShell-managed gateway. The issue-triggered test makes a new gateway on hyp0 for each run (docs/setup-credentials.md, section 2); the hand-made setup below used the hyp1 gateway `oce-test`.

## State on 2026-12-15

| Piece | State |
|-------|-------|
| OCE cluster | IBM ROKS `oce-test`, id `<cluster-id>`, OpenShift 4.22, 3 workers (bxf.4x16), in the `hypc-ibm-00` VPC |
| Its kubeconfig | `ibmcloud ks cluster config --cluster oce-test --admin`. Use a private file: `KUBECONFIG=/some/path ...` so `~/.kube/config` is untouched. |
| Outbound internet from oce-test | Works since a manual rule was added to the cluster security group `kube-<cluster-id>`: outbound tcp 443 to 0.0.0.0/0. It is not in terraform. |
| Envoy Gateway | v1.6.7 installed from the upstream `install.yaml` (checksum `9a250c69...088df8`), Gateway API CRDs left alone, GatewayClass `eg` Accepted. A RoleBinding gives SCC `nonroot-v2` to its two service accounts. |
| cert-manager | v1.18.2, upstream manifest (the cluster has no OperatorHub catalogs). |
| hyp1 gateway | `oce-test`, id `<gateway-id>`, namespace `openshell-<gw-hash>`, `dedicated_route=true`, `workspace_mode=managed`, on the hub cluster `hypc-ibm-01`. Pods, certificates and per-gateway Gateway are Ready. |
| Gateway hostnames | `gw-openshell-<gw-hash>.hyp1-hub.infra.hypershell.app` and `*.gw-openshell-<gw-hash>.hyp1-hub.infra.hypershell.app` (expected from the spec; confirm). |
| hyp1 pod-label allowance | gitops PR openshift-online/hypershell-gitops#4204 (open at the time of writing) sets `GATEWAY_ALLOWED_POD_LABELS` on the hyp1 hub controller. |
| HyperShell #1444 | Merged. The live hyp1 control-plane image was `...control-plane-main@sha256:0399f485...`. Whether it includes #1444 is **not checked**. |
| hyp1 URLs | Keycloak `https://keycloak.hyp1.infra.hypershell.app/realms/hypershell`. API behind `https://hyp1.infra.hypershell.app/api/hypershell/v1` (401 without a token). gRPC `grpc.hyp1.infra.hypershell.app:443`. |

## Not done yet (the setup still to build)

1. Check that #4204 is merged and applied, and that hyp1's control plane includes #1444 (gateway certificates should carry `*.openshell.localhost`).
2. Create the `oce` gateway service account with role `openshell-admin` on gateway `oce-test` (`hsctl create serviceAccount --gateway-id ...`). Not tried. The earlier 403 problem (gitops #3804) affects platform service accounts, which use a different Keycloak call. #3804 is merged and applied to hyp1's Keycloak app.
3. Install OCE on `oce-test`. The chart is `deploy/helm/openclaw-enterprise` in the OCE repo (local copy `~/work/github/openclaw/oce/main`). Needs a PostgreSQL database, OIDC credentials of the `oce` service account, and the gateway CA bundle (OCE must trust the public gateway certificate and Keycloak). The kind recipe is on HyperShell branch `fix/oce-kind-managed-gateway` (`deploy/oce-kind/`, `docs/runbooks/oce-gateway.md`); it is the best written guide, but it is for kind with OCE and the gateway in one cluster.
4. Make OCE callbacks public. Sandboxes call OCE on `gatewayRouting.private.hostname` (default `occ-gateway-<hash>.envoy-gateway-system.svc`, cluster-internal). Set it to a public DNS name with `endpointPort: 443`, a public load balancer and a public certificate. Set `gatewayRouting.private.remoteNodeCidrs` to the hyp1 egress addresses. The credential-proxy path was not traced.
5. Point OCE's gateway endpoint at the external gRPC host `gw-<ns>.hyp1-hub.infra.hypershell.app:443`. OCE takes the agent host from the gateway's `getService` reply and only swaps the port, so the sandbox host should be `<sandbox>--<svc>.gw-<ns>.hyp1-hub...`. Not verified on a live gateway.
6. Apply OCE's NetworkPolicies on `hypc-ibm-01` (gateway namespace and each workspace namespace) with `deploy/oce-kind/service-policies.py` and `activate-oce.sh`. These write on the gateway's cluster, so they need admin there. Whether hyp1's Argo CD prunes them is unknown.
7. Give the Envoy proxy pods OCE creates the `nonroot-v2` SCC (they use a fixed uid).

## Traps already met

- ROKS egress: the per-cluster security group has no outbound 443 by default in this VPC.
- OpenShift SCC rejects fixed-uid images (Envoy). Bind `nonroot-v2` per service account.
- hsctl shares one config file across sessions. Set `HYPERSHELL_CONFIG` to a private file and check the saved URL before every write. `hsctl login --no-browser` needs `--issuer-url` when the API URL answers 401 to discovery.
- `hypc-ibm-01` is a rendered clone of `hypc-ibm-golden`: change the golden (a feature in `clone.json`), run `bin/clone-ibm-cluster --update`, and update `specs/fleet.yaml` by hand.
- Deployed environments are in the private gitops repo `~/work/github/hypershell/hypershell-gitops/ugitops/main`. Any change there is for the user to approve.
- Commits use `Assisted-by: Claude`, not `Co-Authored-By`.
