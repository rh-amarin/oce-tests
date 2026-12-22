#!/usr/bin/env python3
"""Protected Kubernetes lifecycle for one inference relay.

Only trusted runner code may supply the kubeconfig, upstream key, source hash,
network destinations and journal. Candidate code never sees the upstream key.
Unknown create/delete outcomes retain journal ownership for reconciliation.
"""
import base64
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import time

import oce_coordinator as journal
import oce_ephemeral_identity as identity
import oce_inference_proxy as proxy
import oce_relay_resources as resources

CLUSTER_API = 'https://c111-e.us-east.containers.cloud.ibm.com:31195'


class RelayError(ValueError):
    pass


class RelayUncertain(RelayError):
    pass


class KubectlClient:
    def __init__(self, kubeconfig, binary='kubectl'):
        if not isinstance(kubeconfig, str) or not os.path.isabs(kubeconfig):
            raise RelayError('trusted kubeconfig is required')
        self.binary, self.kubeconfig = binary, kubeconfig
        try:
            config = json.loads(self._run('config', 'view', '--minify', '-o', 'json', collect=True))
            clusters = config['clusters']
            if (not isinstance(clusters, list) or len(clusters) != 1 or
                    clusters[0]['cluster']['server'] != CLUSTER_API or
                    clusters[0]['cluster'].get('insecure-skip-tls-verify') is True):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise RelayError('kubeconfig does not select the trusted test cluster') from None

    def _run(self, *args, data=None, collect=False, timeout=60):
        try:
            proc = subprocess.run([self.binary, '--kubeconfig', self.kubeconfig, *args], input=data,
                                  stdin=subprocess.DEVNULL if data is None else None,
                                  stdout=subprocess.PIPE if collect else subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=timeout, check=False)
            if proc.returncode or collect and len(proc.stdout) > 2_000_000:
                raise RelayError('Kubernetes request failed')
            return proc.stdout
        except (OSError, subprocess.TimeoutExpired):
            raise RelayError('Kubernetes request failed') from None

    def get_namespace(self, namespace):
        raw = self._run('get', 'namespace', namespace, '--ignore-not-found', '-o', 'json', collect=True)
        if not raw.strip():
            return None
        try:
            value = json.loads(raw)
            uid = value['metadata']['uid']
            if value['metadata']['name'] != namespace or not isinstance(uid, str) or not uid:
                raise ValueError
            return uid
        except (ValueError, KeyError, TypeError):
            raise RelayError('namespace response is invalid') from None

    def create_namespace(self, namespace):
        raw = self._run('create', 'namespace', namespace, '-o', 'json', collect=True)
        try:
            value = json.loads(raw)
            uid = value['metadata']['uid']
            if value['metadata']['name'] != namespace or not isinstance(uid, str) or not uid:
                raise ValueError
            return uid
        except (ValueError, KeyError, TypeError):
            raise RelayError('namespace creation is uncertain') from None

    def create_objects(self, objects):
        self._run('create', '-f', '-', data=json.dumps(objects, separators=(',', ':')).encode())

    def create_secret(self, namespace, token, upstream):
        secret = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'relay-secrets', 'namespace': namespace},
                  'type': 'Opaque', 'data': {'token': base64.b64encode(token.encode()).decode('ascii'),
                                             'upstream': base64.b64encode(upstream.encode()).decode('ascii')}}
        self.create_objects(secret)

    def wait_ready(self, namespace, host):
        self._run('-n', namespace, 'rollout', 'status', 'deployment/relay', '--timeout=120s', timeout=130)
        for _ in range(12):
            try:
                result = subprocess.run(['curl', '--silent', '--fail', '--max-time', '10', '-o', os.devnull,
                                         'https://' + host + '/healthz'], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12, check=False)
                if result.returncode == 0:
                    return True
            except (OSError, subprocess.TimeoutExpired):
                pass
            time.sleep(5)
        return False

    def delete_namespace(self, namespace, uid):
        options = {'apiVersion': 'v1', 'kind': 'DeleteOptions', 'preconditions': {'uid': uid}}
        self._run('delete', '--raw', '/api/v1/namespaces/' + namespace, '-f', '-',
                  data=json.dumps(options, separators=(',', ':')).encode())
        for _ in range(40):
            current = self.get_namespace(namespace)
            if current is None:
                return True
            if current != uid:
                raise RelayError('namespace identity changed')
            time.sleep(3)
        return False


class WorkerRelay:
    def __init__(self, directory, source, source_sha256, domain, dns_ip, upstream_ips,
                 upstream_key_file, client):
        if not isinstance(directory, str) or not os.path.isabs(directory):
            raise RelayError('private relay directory is required')
        self.directory, self.source, self.source_sha256 = Path(directory), source, source_sha256
        self.domain, self.dns_ip, self.upstream_ips = domain, dns_ip, upstream_ips
        self.upstream_key_file, self.client = upstream_key_file, client
        self.paths = {}

    def begin(self, store, run_id, worker_id, generation, execution_id):
        deadline = int(time.time()) + 3600
        plan = resources.build(execution_id, self.domain, self.dns_ip, self.upstream_ips,
                               self.source, self.source_sha256, deadline)
        namespace, host = plan['namespace'], plan['host']
        path = str(self.directory / ('relay-' + hashlib.sha256(execution_id.encode()).hexdigest()[:24] + '.token'))
        identity._private_destination(path)
        key = proxy._read_secret(self.upstream_key_file, 16384)
        token = secrets.token_urlsafe(48)
        if self.client.get_namespace(namespace) is not None:
            raise RelayError('relay namespace already exists')
        journal.transact(store, journal.reserve_relay, run_id, worker_id, generation, execution_id, namespace, host)
        self.paths[execution_id] = path
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'w', encoding='ascii') as stream:
                stream.write(token)
            uid = self.client.create_namespace(namespace)
            journal.transact(store, journal.record_relay_namespace, run_id, worker_id, generation, execution_id, uid)
            items = plan['objects']['items']
            # Apply the network boundary before placing any key or starting a pod.
            self.client.create_objects(items[0])
            self.client.create_secret(namespace, token, key)
            self.client.create_objects({'apiVersion': 'v1', 'kind': 'List', 'items': items[1:]})
            if self.client.wait_ready(namespace, host) is not True:
                raise RelayError('relay did not become ready')
            journal.transact(store, journal.record_relay, run_id, worker_id, generation, execution_id)
            return True
        except Exception:
            raise RelayUncertain('relay creation requires reconciliation') from None

    def connection(self, execution_id):
        path = self.paths.get(execution_id)
        if not path or not Path(path).is_file() or Path(path).is_symlink():
            raise RelayError('relay token is unavailable')
        suffix = hashlib.sha256(execution_id.encode()).hexdigest()[:16]
        return {'host': 'oce-relay-' + suffix + '.' + self.domain, 'token_file': path}

    def end(self, store, run_id, worker_id, generation, execution_id):
        owned = False
        try:
            _, state = store.read()
            if state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation}:
                raise ValueError
            run = state['runs'][run_id]
            attempt = run['attempts'][-1]
            relay = attempt['relay']
            if (attempt['execution_id'] != execution_id or run['state'] not in ('testing', 'cleaning', 'cleanup_blocked') or
                    relay.get('state') not in ('creating', 'active') or not relay.get('namespace_uid')):
                raise ValueError
            owned = True
            namespace, uid = relay['namespace'], relay['namespace_uid']
            expected = 'oce-relay-' + hashlib.sha256(execution_id.encode()).hexdigest()[:16]
            if namespace != expected or not isinstance(uid, str) or not re.fullmatch(r'[A-Za-z0-9-]{10,64}', uid):
                raise ValueError
            current = self.client.get_namespace(namespace)
            if current is not None and (current != uid or self.client.delete_namespace(namespace, uid) is not True):
                raise ValueError
            journal.transact(store, journal.clear_relay, run_id, worker_id, generation, execution_id, True)
            return True
        except Exception:
            raise RelayUncertain('relay cleanup requires reconciliation') from None
        finally:
            path = self.paths.pop(execution_id, None) if owned else None
            if path:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
