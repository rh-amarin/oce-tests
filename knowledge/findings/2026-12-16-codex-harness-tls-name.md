# The codex harness fails its status check

- Symptom: with `AGENT_HARNESS=codex` the agent never becomes ready.
- Cause: OCE checks the agent status with the gateway host as the TLS name. HyperShell routes by that name, so the check reaches the wrong place.
- Fix: none in the script. Use the default `openclaw` harness, which skips that check.
- Check: `AGENT_HARNESS=openclaw` passes end to end.
- Source: README of rh-amarin/oce-tests, "Known limits".
