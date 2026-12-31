#!/usr/bin/env python3
"""Start and remove one bounded model relay using the existing kubeconfig."""
import base64
import hashlib
import json
import os
import re
import stat
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_inference_proxy as proxy
import oce_relay_resources as resources

API = 'https://c111-e.us-east.containers.cloud.ibm.com:31195'


def k(*args, data=None):
    p = subprocess.run(['kubectl', '--kubeconfig', os.environ['KUBECONFIG'], *args], input=data,
                       stdin=subprocess.DEVNULL if data is None else None, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, check=False, timeout=150)
    if p.returncode or len(p.stdout) > 2_000_000:
        raise ValueError('Kubernetes request failed')
    return p.stdout


def namespace(name):
    raw = k('get', 'namespace', name, '--ignore-not-found', '-o', 'json')
    if not raw.strip():
        return None
    value = json.loads(raw)
    if value['metadata']['name'] != name:
        raise ValueError('namespace identity mismatch')
    return value['metadata']['uid']


def create(value):
    k('create', '-f', '-', data=json.dumps(value, separators=(',', ':')).encode())


def check_cluster():
    config = json.loads(k('config', 'view', '--minify', '-o', 'json'))
    clusters = config['clusters']
    if len(clusters) != 1 or clusters[0]['cluster']['server'] != API or clusters[0]['cluster'].get('insecure-skip-tls-verify') is True:
        raise ValueError('unexpected Kubernetes API')


def start(directory, execution, upstream_path):
    root = Path(directory)
    state, token_file = root / 'relay.json', root / 'relay.token'
    info = root.lstat()
    if (not root.is_absolute() or root.is_symlink() or not stat.S_ISDIR(info.st_mode) or
            info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077 or state.exists() or token_file.exists()):
        raise ValueError('relay directory is not private or state already exists')
    def phase(value):
        if os.getenv('OCE_TRUSTED_JOB') == 'yes':
            (root/'relay-phase').write_text(value)
    phase('cluster')
    check_cluster()
    domain = k('get', 'ingresses.config.openshift.io', 'cluster', '-o', 'jsonpath={.spec.domain}').decode().strip()
    dns = k('-n', 'openshift-dns', 'get', 'service', 'dns-default', '-o', 'jsonpath={.spec.clusterIP}').decode().strip()
    phase('dns')
    if os.getenv('OCE_TRUSTED_JOB') == 'yes':
        ips = Path(os.environ['OCE_MODEL_IP_FILE']).read_text().splitlines()
    else:
        ips = sorted({item[4][0] for item in socket.getaddrinfo(proxy.UPSTREAM, 443, socket.AF_INET, socket.SOCK_STREAM)})
    source = (Path(__file__).resolve().parent / 'oce_inference_proxy.py').read_text(encoding='utf-8')
    plan = resources.build(execution, domain, dns, ips, source, hashlib.sha256(source.encode()).hexdigest(), int(time.time()) + 3600)
    phase('namespace')
    name, host = plan['namespace'], plan['host']
    if namespace(name) is not None:
        raise ValueError('relay namespace already exists')
    key = proxy._read_secret(upstream_path, 16384)
    token = secrets.token_urlsafe(48)
    response = json.loads(k('create', 'namespace', name, '-o', 'json'))
    uid = response['metadata']['uid']
    if response['metadata']['name'] != name or not isinstance(uid, str) or not re.fullmatch(r'[A-Za-z0-9-]{10,64}', uid):
        raise ValueError('relay creation is uncertain')
    fd = os.open(state, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump({'namespace': name, 'uid': uid, 'host': host}, stream)
    try:
        fd = os.open(token_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(token)
        phase('resources')
        objects = plan['objects']['items']
        create(objects[0])  # NetworkPolicy must exist before the secret or pod.
        secret = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'relay-secrets', 'namespace': name},
                  'type': 'Opaque', 'data': {'token': base64.b64encode(token.encode()).decode(),
                                             'upstream': base64.b64encode(key.encode()).decode()}}
        create(secret)
        create({'apiVersion': 'v1', 'kind': 'List', 'items': objects[1:]})
        phase('rollout')
        k('-n', name, 'rollout', 'status', 'deployment/relay', '--timeout=120s')
        phase('health')
        for _ in range(12):
            try:
                with urllib.request.urlopen('https://' + host + '/healthz', timeout=10) as response:
                    if response.status == 200:
                        print(host)
                        return
            except OSError:
                pass
            time.sleep(5)
        raise ValueError('relay did not become ready')
    except Exception:
        stop(directory)
        raise


def stop(directory):
    root = Path(directory)
    state, token_file = root / 'relay.json', root / 'relay.token'
    if not state.exists():
        if token_file.exists():
            raise ValueError('relay ownership is unknown')
        return
    check_cluster()
    record = json.loads(state.read_text())
    name, uid = record['namespace'], record['uid']
    if not re.fullmatch(r'oce-relay-[0-9a-f]{16}', name) or not isinstance(uid, str) or not re.fullmatch(r'[A-Za-z0-9-]{10,64}', uid):
        raise ValueError('invalid relay identity')
    current = namespace(name)
    if current is not None:
        if current != uid:
            raise ValueError('relay namespace identity changed')
        options = {'apiVersion': 'v1', 'kind': 'DeleteOptions', 'preconditions': {'uid': uid}}
        k('delete', '--raw', '/api/v1/namespaces/' + name, '-f', '-', data=json.dumps(options).encode())
        for _ in range(40):
            current = namespace(name)
            if current is None:
                break
            if current != uid:
                raise ValueError('relay namespace identity changed')
            time.sleep(3)
        else:
            raise ValueError('relay cleanup is uncertain')
    token_file.unlink(missing_ok=True)
    state.unlink()


def main():
    try:
        if len(sys.argv) == 5 and sys.argv[1] == 'start':
            start(sys.argv[2], sys.argv[3], sys.argv[4])
        elif len(sys.argv) == 3 and sys.argv[1] == 'stop':
            stop(sys.argv[2])
        else:
            raise ValueError('invalid arguments')
    except Exception:
        print('Inference relay setup or cleanup failed; inspect owned resources.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
