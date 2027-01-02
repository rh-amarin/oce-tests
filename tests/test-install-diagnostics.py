#!/usr/bin/env python3
"""Private log data must never leave the diagnostic allowlist."""
import importlib.util
from pathlib import Path

path = Path(__file__).resolve().parents[1] / 'scripts/install-diagnostics.py'
spec = importlib.util.spec_from_file_location('install_diagnostics', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
canary = 'secret-token-123'
log = f'Error: User "{canary}" cannot create resource "secrets" in API group "" in namespace "{canary}"'
assert module.extract('helm-install', log) == 'helm-install kubernetes-rbac create secrets'
assert module.extract('api-rollout', 'pods forbidden: unable to validate against any security context constraint') == 'api-rollout security-context unknown unknown'
assert module.extract('helm-install', 'forbidden: must use only digest-pinned OCE images') == 'helm-install secret-guard unknown unknown'
assert module.extract(canary, f'permission denied {canary}') == 'unknown permission-denied unknown unknown'
assert module.extract('helm-install', f'cannot get resource "{canary}"') == 'helm-install kubernetes-rbac unknown unknown'
assert canary not in module.extract(canary, log)
print('Install diagnostics: fixed codes only, including hostile input')
