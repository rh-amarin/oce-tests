#!/usr/bin/env python3
"""Durable lifecycle for a distinct, per-run HyperShell runtime gateway.

The caller authenticates the HyperShell session, verifies spoke-cluster cleanup,
and supplies protected journal access. Unknown creates are never retried.
"""
import hashlib
import json
import re
import subprocess
import time
from urllib.parse import urlsplit

import oce_coordinator as journal

ID = re.compile(r'^[A-Za-z0-9]{10,64}$')
NAMESPACE = re.compile(r'^openshell-[0-9a-f]{16}$')
VERSION = re.compile(r'^v?([0-9]+\.[0-9]+\.[0-9]+)(?:-([A-Za-z0-9.]+))?$')


class GatewayError(ValueError):
    pass


def observe(record, expected_id, expected_name):
    """Normalize independently observed ready gateway metadata."""
    if not isinstance(record, dict) or record.get('id') != expected_id or record.get('name') != expected_name:
        raise GatewayError('gateway identity mismatch')
    version = record.get('gateway_version')
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    generation, observed = record.get('generation'), record.get('observed_generation')
    namespace, cluster = record.get('namespace'), record.get('cluster_id')
    if (record.get('phase') != 'Running' or record.get('status') != 'Healthy' or not match or
            type(generation) is not int or type(observed) is not int or generation < 1 or observed < generation or
            not isinstance(namespace, str) or not NAMESPACE.fullmatch(namespace) or
            not isinstance(cluster, str) or not ID.fullmatch(cluster)):
        raise GatewayError('gateway has not reached a verified ready state')
    oidc = record.get('oidc') or {}
    if isinstance(oidc, str):
        try: oidc = json.loads(oidc)
        except ValueError: raise GatewayError('gateway OIDC metadata is invalid') from None
    issuer = oidc.get('issuer') if isinstance(oidc, dict) else None
    endpoint = record.get('route_address') or ''
    if endpoint.startswith('grpcs://'):
        endpoint = 'https://' + endpoint[len('grpcs://'):]
    try:
        for value in (endpoint, issuer):
            parsed = urlsplit(value)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError
    except (ValueError, TypeError):
        raise GatewayError('gateway endpoints are invalid') from None
    return {'id': expected_id, 'version': version, 'build': match.group(2) or match.group(1),
            'ready': True, 'namespace': namespace, 'cluster_id': cluster,
            'gateway_endpoint': endpoint, 'token_endpoint': issuer.rstrip('/') + '/protocol/openid-connect/token'}


class HsctlGatewayClient:
    def __init__(self, binary='hsctl'):
        self.binary = binary

    def _run(self, *args, timeout=60):
        try:
            proc = subprocess.run([self.binary, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=timeout, check=False)
            if proc.returncode or len(proc.stdout) > 2_000_000:
                raise GatewayError('HyperShell gateway request failed')
            return proc.stdout
        except (OSError, subprocess.TimeoutExpired):
            raise GatewayError('HyperShell gateway request failed') from None

    def create_once(self, name):
        try:
            value = json.loads(self._run('create', 'gateway', '--name', name,
                '--placement-selector', 'network/public', '--placement-selector', 'provider/ibm',
                '--placement-selector', 'runtime/kata'))
            if value.get('name') != name or not isinstance(value.get('id'), str) or not ID.fullmatch(value['id']):
                raise ValueError
            return value['id']
        except (ValueError, TypeError):
            raise GatewayError('gateway creation outcome requires reconciliation') from None

    def get(self, gateway_id):
        if not isinstance(gateway_id, str) or not ID.fullmatch(gateway_id):
            raise GatewayError('invalid gateway id')
        try:
            result = json.loads(self._run('get', 'gateway', gateway_id))
            if not isinstance(result, dict):
                raise ValueError
            return result
        except ValueError:
            raise GatewayError('invalid gateway response') from None

    def delete_once(self, gateway_id):
        if not isinstance(gateway_id, str) or not ID.fullmatch(gateway_id):
            raise GatewayError('invalid gateway id')
        self._run('delete', 'gateway', gateway_id, '--yes')


class WorkerGateway:
    def __init__(self, client, confirm_absence):
        self.client, self.confirm_absence = client, confirm_absence
        self.current = None

    def begin(self, store, run_id, worker_id, generation, timeout=600):
        name = 'oce-runtime-' + hashlib.sha256(run_id.encode()).hexdigest()[:16]
        journal.transact(store, journal.reserve_test_gateway, run_id, worker_id, generation, name)
        try:
            gateway_id = self.client.create_once(name)
            journal.transact(store, journal.record_test_gateway, run_id, worker_id, generation, gateway_id)
        except Exception:
            raise GatewayError('gateway creation requires reconciliation') from None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                info = observe(self.client.get(gateway_id), gateway_id, name)
                journal.transact(store, journal.ready_test_gateway, run_id, worker_id, generation,
                                 gateway_id, info['version'], info['build'], info['namespace'], info['cluster_id'])
                self.current = info
                return info
            except GatewayError:
                time.sleep(10)
        raise GatewayError('gateway did not become ready')

    def end(self, store, run_id, worker_id, generation):
        try:
            _, state = store.read()
            if state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation}:
                raise ValueError
            record = state['runs'][run_id]['test_gateway']
            if record['state'] == 'removed':
                return True
            if record['state'] in ('ready', 'provisioning'):
                observed = self.client.get(record['id'])
                namespace, cluster_id = observed.get('namespace'), observed.get('cluster_id')
                if observed.get('id') != record['id'] or observed.get('name') != record['name']:
                    raise ValueError
                journal.transact(store, journal.mark_test_gateway_deleting, run_id, worker_id, generation,
                                 record['id'], namespace, cluster_id)
                try:
                    self.client.delete_once(record['id'])
                    journal.transact(store, journal.record_test_gateway_delete_accepted,
                                     run_id, worker_id, generation, record['id'])
                except Exception:
                    pass
                _, state = store.read()
                record = state['runs'][run_id]['test_gateway']
            if (record['state'] != 'deleting' or record.get('delete_accepted') is not True or
                    self.confirm_absence(record) is not True):
                raise ValueError
            journal.transact(store, journal.clear_test_gateway, run_id, worker_id, generation, record['id'], True)
            self.current = None
            return True
        except Exception:
            raise GatewayError('gateway cleanup requires reconciliation') from None
