#!/usr/bin/env python3
"""Reduce private installer logs to fixed, non-identifying diagnostic codes."""
import re
import sys
from pathlib import Path

PHASES = {'preflight', 'startup-secret', 'dns-policy', 'dns-service',
          'dns-vip-policy', 'helm-setup', 'bootstrap-secret', 'helm-install', 'api-rollout'}
VERBS = {'get', 'list', 'watch', 'create', 'update', 'patch', 'delete'}
RESOURCES = {'secrets', 'configmaps', 'pods', 'deployments', 'services', 'serviceaccounts',
             'networkpolicies', 'roles', 'rolebindings', 'clusterroles', 'clusterrolebindings',
             'securitycontextconstraints', 'jobs', 'persistentvolumeclaims', 'events'}


def extract(phase, log):
    phase = phase.strip() if phase.strip() in PHASES else 'unknown'
    text = log[-2_000_000:]
    reason = 'unknown'
    if re.search(r'oce-installer-secret-guard|must use only digest-pinned OCE images', text, re.I):
        reason = 'secret-guard'
    elif re.search(r'unable to validate against any security context constraint', text, re.I):
        reason = 'security-context'
    elif re.search(r'cannot (?:get|list|watch|create|update|patch|delete) resource', text, re.I):
        reason = 'kubernetes-rbac'
    elif re.search(r'permission denied', text, re.I):
        reason = 'permission-denied'
    elif re.search(r'forbidden', text, re.I):
        reason = 'forbidden'
    elif re.search(r'unauthorized|unauthenticated', text, re.I):
        reason = 'unauthorized'
    match = re.search(r'cannot\s+(get|list|watch|create|update|patch|delete)\s+resource\s+["\']([a-z.]+)["\']', text, re.I)
    verb, resource = ('unknown', 'unknown')
    if match:
        verb, resource = (x.lower() for x in match.groups())
        verb = verb if verb in VERBS else 'unknown'
        resource = resource if resource in RESOURCES else 'unknown'
    return f'{phase} {reason} {verb} {resource}'


if __name__ == '__main__':
    phase = Path(sys.argv[1]).read_text(errors='replace') if Path(sys.argv[1]).is_file() else ''
    with open(sys.argv[2], 'rb') as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 2_000_000))
        log = f.read().decode('utf-8', 'replace')
    print(extract(phase, log))
