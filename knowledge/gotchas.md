# OCE install gotchas

One line per known problem. Newest last. Each line links to its finding.
The fixer reads this file first.

- The `codex` harness fails the status check (TLS name is the gateway host); use `openclaw`. [finding](findings/2026-12-16-codex-harness-tls-name.md)
- OCE commits before `e4d5307a` lack the Helm values the script needs (`gatewayRouting.private.tlsMode`); the images step stops early. [finding](findings/2026-12-16-old-commits-lack-tlsmode.md)
