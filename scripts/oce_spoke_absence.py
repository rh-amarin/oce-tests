#!/usr/bin/env python3
"""Read-only proof that a deleted gateway has no Kubernetes namespaces.

The caller provisions a protected mapping from HyperShell cluster ID to a
read-only kubeconfig and exact TLS-verified API endpoint. Namespace absence is
checked only after HyperShell has accepted deletion of the recorded gateway.
"""
import json
import os
import re
import subprocess
from urllib.parse import urlsplit

GATEWAY_NS = re.compile(r'^openshell-[0-9a-f]{16}$')
CLUSTER_ID = re.compile(r'^[A-Za-z0-9]{10,64}$')


class AbsenceError(ValueError):
    pass


class SpokeAbsence:
    def __init__(self, kubeconfig, cluster_id, server, binary='kubectl'):
        if (not isinstance(kubeconfig, str) or not os.path.isabs(kubeconfig) or
                not isinstance(cluster_id, str) or not CLUSTER_ID.fullmatch(cluster_id) or not isinstance(server, str)):
            raise AbsenceError('invalid spoke identity')
        try:
            url = urlsplit(server)
            if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError
        except ValueError:
            raise AbsenceError('invalid spoke endpoint') from None
        self.kubeconfig, self.cluster_id, self.server, self.binary = kubeconfig, cluster_id, server, binary
        try:
            config = json.loads(self._run('config', 'view', '--minify', '-o', 'json'))
            clusters = config['clusters']
            if (not isinstance(clusters, list) or len(clusters) != 1 or
                    clusters[0]['cluster']['server'] != server or
                    clusters[0]['cluster'].get('insecure-skip-tls-verify') is True):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise AbsenceError('spoke kubeconfig does not match the trusted endpoint') from None

    def _run(self, *args):
        try:
            result = subprocess.run([self.binary, '--kubeconfig', self.kubeconfig, *args],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=30, check=False)
            if result.returncode or len(result.stdout) > 10_000_000:
                raise AbsenceError('spoke inventory is unavailable')
            return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            raise AbsenceError('spoke inventory is unavailable') from None

    def __call__(self, gateway):
        if (not isinstance(gateway, dict) or gateway.get('state') != 'deleting' or
                gateway.get('delete_accepted') is not True or gateway.get('cluster_id') != self.cluster_id or
                not isinstance(gateway.get('namespace'), str) or not GATEWAY_NS.fullmatch(gateway['namespace'])):
            raise AbsenceError('gateway is not bound to this spoke deletion')
        try:
            value = json.loads(self._run('get', 'namespaces', '-o', 'json'))
            items = value['items']
            if not isinstance(items, list):
                raise ValueError
            names = [item['metadata']['name'] for item in items]
            if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
                raise ValueError
            base = gateway['namespace']
            return not any(name == base or name.startswith(base + '-') for name in names)
        except (ValueError, KeyError, TypeError):
            raise AbsenceError('spoke namespace inventory is invalid') from None
