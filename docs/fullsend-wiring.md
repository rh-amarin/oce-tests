# Wire the fixer through fullsend (option A)

Status: guide. Steps 1-4 are yours (they need your hyp0 and GCP rights).
Step 5 is code; Claude can do it after steps 1-4 work.
Repository: the public repository `rh-amarin/oce-tests`.

Why public: hyp0 runs repository verification in `enforce` mode (since
2026-12-14, read from the hyp0 database). In that mode the API accepts only a
public repository, and imports a registration only after it is `Verified`.
A SecretSource is optional; it only raises the anonymous GitHub rate limit.
The run logs and issue reports of a public repository are public too.
Secrets stay masked and scrubbed.

## How it fits together

1. The install still runs in the controller on the runner. It needs no model.
2. After a failed round, the run creates a disposable OpenShell gateway on hyp0.
   It runs `fullsend run oce-fixer` in a sandbox on that gateway, then deletes the gateway.
3. To create a gateway, the run needs `gateway:creator` on hyp0. A CI run gets it
   only as an imported **PlatformServiceAccount** (SEC-RBAC-39). A `CITrust`
   cannot create gateways.
4. An imported account comes from the `.hypershell` directory of a `Verified`
   **Repository**, and may only trust that same repository's workflows.
5. Inference goes to Vertex through the gateway's `google-cloud` provider.
   The sandbox sees only a placeholder token.

## Step 1. The account files (done)

- `.hypershell/platform/repository.yaml`: the registration.
- `.hypershell/platform/oce-fixer-psa.yaml`: the account `oce-fixer`. It trusts only
  this repository, environment `oce-test` and `oce-test.yml` at `main`.

## Step 2. Register the Repository on hyp0

Use a private `HYPERSHELL_CONFIG`, and check the saved URL is
`https://api.hyp0.infra.hypershell.app` before each write.

```bash
hsctl apply -f .hypershell/platform/repository.yaml
```

The new registration is `Pending`. It has a public `challenge_id` and a secret
`challenge`, which only the registrant and owners can read.

## Step 3. Verify it

1. Read the challenge: `hsctl get repository rh-amarin/oce-tests -o json`.
2. Commit `.hypershell/registration.yaml` to `main` with that challenge, in the
   format the verification spec gives (`specs/platform/data-model.spec.md`,
   PLAT-DATA-38/39). The owners of the registration come from this file.
3. Wait for `verification_state` `Verified`. Then check the account:
   `hsctl get platformServiceAccount oce-fixer -o json`. Expected: active,
   role `gateway:creator`, the federated credential above.

## Step 4. Vertex key for the gateway provider

1. In a GCP project with Claude on Vertex enabled (HyperShell uses
   `hypershell-976970`), create a service account with only
   `roles/aiplatform.user`.
2. Pipe a key for it straight into a GitHub secret, never to disk:

```bash
gcloud iam service-accounts keys create /dev/stdout --project "$PROJECT" \
  --iam-account "oce-fixer-vertex@${PROJECT}.iam.gserviceaccount.com" 2>/dev/null |
  gh secret set OCE_VERTEX_SA_KEY --env oce-test --repo rh-amarin/oce-tests
```

3. Set the variables `OCE_VERTEX_PROJECT_ID` and `OCE_VERTEX_REGION` (`global`).
4. If you lack IAM rights in that project, ask its owner for the key, or use
   your own project with the model enabled.

## Step 5. Workflow changes (code)

1. Copy from `openshift-online/hypershell`: `keyless-exchange.sh`,
   `hosted-install.sh` (pinned fullsend, openshell, hsctl with signature check),
   `vertex_provider.py`, and the gateway login helper.
2. On the first failed round only (lazy, to save cost):
   1. GitHub OIDC token, exchanged at the hyp0 CI token broker as `oce-fixer`.
   2. `hsctl apply` a Gateway `oce-fix-<run>`, mint its admin service account,
      `openshell` login.
   3. Create the `google-cloud` provider from `OCE_VERTEX_SA_KEY`.
3. Each fixer call becomes `fullsend run oce-fixer` with the fixer input mounted
   through `host_files`. The fixer returns its patch inside the result JSON,
   because the sandbox's files do not come back to the runner. Extend
   `oce-fixer-result.schema.json` with a `patch` field.
4. Always delete the gateway at the end (`if: always()`).
5. Workflow permissions: add `id-token: write` to the run job.

## Test

1. Step 3 check: the account is active with `gateway:creator`.
2. A dispatch run with the fixer on and a planted script bug (test plan T8):
   expect a gateway created, a fixer result, PASS in round 2, gateway deleted.
3. Check the hyp0 gateway list afterwards: no `oce-fix-*` left.
