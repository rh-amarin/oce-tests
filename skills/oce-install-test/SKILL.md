---
name: oce-install-test
description: >
  Install OCE (OpenClaw Enterprise) on the oce-test cluster with SSO, check it,
  report on the issue, then delete it. Fix the install script when a step breaks
  and record what was learned. Triggers on: "OCE install test", the
  agent/oce-test label, "why did the OCE test fail".
---

# OCE install test

## What runs

1. A person with write access adds `agent/oce-test` to an issue made from the
   "OCE install test" form.
2. `.github/workflows/oce-test.yml` checks who added the label (`scripts/gate.py`).
3. `scripts/run-oce-test.sh run` runs `install-oce.sh run` with the
   prefix `fs<issue>`. It allows 3 rounds and 30 minutes, whichever ends first.
4. After a failed round, the fixer (`.fullsend/agents/oce-fixer.md`) gets the
   redacted log and the scripts. It returns a patch and a finding.
   `scripts/guard-patch.sh` checks the patch. The next round resumes at the failed step.
5. `scripts/run-oce-test.sh cleanup` always deletes the install.
6. The report goes on the issue. Fixes and findings go into one pull request.

## Where knowledge lives

- `knowledge/gotchas.md`: one line per known problem. Read it first.
- `knowledge/findings/<date>-<slug>.md`: one problem each: symptom, cause, fix, check.

## Reading a result

- PASS in round 1: OCE `latest` installs as the script expects.
- PASS in a later round: the script needed a fix. Review the learning PR.
- FAIL with cause `upstream`: OCE itself is broken. File it with OCE, not here.
- FAIL with cause `environment`: oce-test, the hyp1 gateway, Keycloak or a credential. See `docs/setup-credentials.md`.
- LEFTOVER in Cleanup: the install is still there. The nightly sweep retries.
  By hand: `CONFIRM=yes install-oce.sh delete fs<issue>`.

## Limits that never change from inside a run

Rounds, the time limit, the paths the fixer may edit, and the safety checks in
the scripts. Change them only by a reviewed PR to the controller or the guard.
