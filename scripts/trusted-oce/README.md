# Trusted OCE helper snapshot

These files are copied without modification from the OCE MIT-licensed source at
commit `ee08dc441b6924fcf7fed2b7364f4f3482e6bee7`, under
`docs/snippets/openshell-quickstart/`. The matching license is in this directory.

The hosted test runner uses this reviewed snapshot for privileged operator
helpers. It must not source helper shell code from the OCE release under test.
Changing this snapshot is a protected controller change and requires separate
review and compatibility testing. Sandboxed installer code can still use the
release's own helpers under its restricted identity.
