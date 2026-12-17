# Old OCE commits lack gatewayRouting.private.tlsMode

- Symptom: the `images` step stops with "predates gatewayRouting.private.tlsMode".
- Cause: OCE commits before `e4d5307a` have no public callback certificate option. Sandboxes on hyp1 then cannot enroll.
- Fix: none in the script; this guard is on purpose. Test a newer commit or the `latest` channel.
- Check: `OCE_COMMIT` at or after `e4d5307a` passes the images step.
- Source: README of rh-amarin/oce-tests, "Known limits".
