#!/usr/bin/env python3
"""Run an explicitly requested OCE image build and reconcile its resources."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'docker.io/moby/buildkit@sha256:0d706fe3ed5604c894881c3c2b15a15f786f90520c3e40d3954b93c03db52585'
REPO = 'quay.io/amarin/oce-tests'


def identity():
    issue, run = os.environ['ISSUE'], os.environ['GITHUB_RUN_ID']
    if not re.fullmatch(r'[0-9]{1,15}', issue) or not re.fullmatch(r'[0-9]{1,15}', run):
        raise ValueError('invalid run identity')
    return issue, run, 'oce-build-' + run


def kubectl(*args, data=None, check=True, timeout=60):
    return subprocess.run(['kubectl', '--request-timeout=30s', *args], input=data,
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, check=check)


def cleanup():
    issue, run, namespace = identity()
    result = kubectl('get', 'namespace', namespace, '-o', 'json', '--ignore-not-found', check=False)
    if result.returncode:
        raise RuntimeError('cannot inspect builder namespace')
    if not result.stdout.strip():
        return
    labels = json.loads(result.stdout)['metadata'].get('labels', {})
    marker = Path(os.environ['WORK_DIR']) / 'custom-build-owner.json'
    try:
        owner = json.loads(marker.read_text())
    except (OSError, ValueError):
        raise RuntimeError('builder namespace ownership could not be verified') from None
    if (owner.get('run') != run or owner.get('issue') != issue
            or not re.fullmatch(r'[0-9a-f]{32}', owner.get('nonce', ''))
            or labels.get('oce-test-run') != run or labels.get('oce-test-issue') != issue
            or labels.get('oce-test-owner') != owner['nonce']):
        raise RuntimeError('builder namespace ownership could not be verified')
    kubectl('delete', 'namespace', namespace, '--wait=true', '--timeout=180s', timeout=200)
    result = kubectl('get', 'namespace', namespace, '-o', 'name', '--ignore-not-found')
    if result.stdout.strip():
        raise RuntimeError('builder namespace cleanup is uncertain')


def job_spec(issue, run, namespace, sha):
    return {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'name': 'builder', 'namespace': namespace},
            'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 7200,
                     'template': {'spec': {'serviceAccountName': 'oce-custom-builder', 'automountServiceAccountToken': False,
                       'restartPolicy': 'Never', 'containers': [{'name': 'builder', 'image': IMAGE,
                         'command': ['/bin/sh', '/probe/build.sh'],
                         'env': [{'name': 'SOURCE_SHA', 'value': sha}, {'name': 'ISSUE', 'value': issue},
                                 {'name': 'RUN_ID', 'value': run}],
                         'resources': {'requests': {'cpu': '1800m', 'memory': '8Gi', 'ephemeral-storage': '15Gi'},
                                       'limits': {'cpu': '3900m', 'memory': '12Gi', 'ephemeral-storage': '35Gi'}},
                         'securityContext': {'privileged': True, 'runAsUser': 1000},
                         'volumeMounts': [{'name': 'script', 'mountPath': '/probe', 'readOnly': True},
                                          {'name': 'quay', 'mountPath': '/credentials', 'readOnly': True},
                                          {'name': 'scratch', 'mountPath': '/tmp'}]}],
                       'volumes': [{'name': 'script', 'configMap': {'name': 'build-script', 'defaultMode': 365}},
                                   {'name': 'quay', 'secret': {'secretName': 'registry', 'defaultMode': 292}},
                                   {'name': 'scratch', 'emptyDir': {'sizeLimit': '35Gi'}}]}}}}


def phase(value):
    (Path(os.environ['WORK_DIR']) / 'custom-build-phase').write_text(value)


def failure_category(log):
    text = log.lower()
    if 'no space left on device' in text or 'ephemeral local storage' in text:
        return 'storage'
    if 'tsdown-build:memory-refusal' in text or 'out of memory' in text:
        return 'memory'
    if 'certificate verification failed' in text or 'certificate signed by unknown authority' in text:
        return 'tls'
    if 'quay.io' in text and ('unauthorized' in text or 'denied' in text):
        return 'registry-authorization'
    if 'connection timed out' in text or 'network is unreachable' in text:
        return 'network'
    return 'job-failed'


def wait_for_owner_ack(nonce):
    ack = Path(os.environ['WORK_DIR']) / ('custom-build-owner-ack-' + nonce)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if ack.is_file():
            return
        time.sleep(2)
    raise RuntimeError('builder cleanup ownership was not acknowledged')


def inspect_spec(namespace, images):
    image = (ROOT / 'policies/installer-image').read_text().strip()
    if not re.fullmatch(r'quay[.]io/amarin/hypershell-oce@sha256:[0-9a-f]{64}', image):
        raise ValueError('unexpected inspector image')
    return {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'name': 'inspector', 'namespace': namespace},
            'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 300, 'template': {'spec': {
                'automountServiceAccountToken': False, 'restartPolicy': 'Never',
                'containers': [{'name': 'inspector', 'image': image, 'command': ['/bin/sh', '/probe/inspect.sh'],
                    'env': [{'name': 'CONTROLLER_IMAGE', 'value': images['controller']},
                            {'name': 'RUNTIME_IMAGE', 'value': images['runtime']}],
                    'resources': {'requests': {'cpu': '50m', 'memory': '128Mi'},
                                  'limits': {'cpu': '500m', 'memory': '512Mi'}},
                    'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
                    'volumeMounts': [{'name': 'script', 'mountPath': '/probe', 'readOnly': True}]}],
                'volumes': [{'name': 'script', 'configMap': {'name': 'inspect-script', 'defaultMode': 365}}]}}}}


def wait_job(namespace, name, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status = json.loads(kubectl('-n', namespace, 'get', 'job', name, '-o', 'json').stdout).get('status', {})
        if status.get('succeeded', 0) > 0:
            return
        if status.get('failed', 0) > 0:
            logs = kubectl('-n', namespace, 'logs', 'job/' + name, '--tail=1000', check=False).stdout
            phase(failure_category(logs))
            raise RuntimeError('custom image job failed')
        time.sleep(15)
    phase('timeout')
    raise RuntimeError('custom image job timed out')


def build():
    issue, run, namespace = identity()
    sha = os.environ['OCE_COMMIT']
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('custom builds require a resolved commit')
    user, password = Path('/sandbox/trusted/quay-username'), Path('/sandbox/trusted/quay-password')
    if not user.is_file() or not password.is_file() or not user.stat().st_size or not password.stat().st_size:
        raise RuntimeError('Quay credentials unavailable')
    nonce = secrets.token_hex(16)
    marker = Path(os.environ['WORK_DIR']) / 'custom-build-owner.json'
    marker.write_text(json.dumps({'run': run, 'issue': issue, 'nonce': nonce}))
    ns = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace,
          'labels': {'oce-test-run': run, 'oce-test-issue': issue, 'oce-test-owner': nonce,
                     'app.kubernetes.io/managed-by': 'oce-test-builder'}}}
    phase('namespace')
    # The runner must receive ownership evidence before any namespace exists.
    wait_for_owner_ack(nonce)
    # Never adopt an existing namespace, even if it happens to have our labels.
    kubectl('create', '-f', '-', data=json.dumps(ns))
    try:
        phase('service-account')
        kubectl('-n', namespace, 'create', 'serviceaccount', 'oce-custom-builder')
        phase('role-binding')
        kubectl('-n', namespace, 'create', 'rolebinding', 'builder-privileged',
                '--clusterrole=system:openshift:scc:privileged', f'--serviceaccount={namespace}:oce-custom-builder')
        phase('config-map')
        kubectl('-n', namespace, 'create', 'configmap', 'build-script', f'--from-file=build.sh={ROOT / "scripts/custom-build-container.sh"}')
        phase('registry-secret')
        kubectl('-n', namespace, 'create', 'secret', 'generic', 'registry',
                f'--from-file=username={user}', f'--from-file=password={password}')
        phase('job-create')
        kubectl('create', '-f', '-', data=json.dumps(job_spec(issue, run, namespace, sha)))
        phase('build')
        wait_job(namespace, 'builder', 7200)
        phase('digest')
        logs = kubectl('-n', namespace, 'logs', 'job/builder', timeout=60).stdout
        digests = {}
        for part in ('CONTROLLER', 'RUNTIME'):
            matches = re.findall(r'^OCE_BUILD_' + part + r'=(sha256:[0-9a-f]{64})$', logs, re.M)
            if len(matches) != 1:
                raise RuntimeError('builder did not provide verified image digests')
            digests[part.lower()] = REPO + '@' + matches[0]
        phase('inspection')
        kubectl('-n', namespace, 'create', 'configmap', 'inspect-script',
                f'--from-file=inspect.sh={ROOT / "scripts/custom-inspect-container.sh"}')
        kubectl('create', '-f', '-', data=json.dumps(inspect_spec(namespace, digests)))
        wait_job(namespace, 'inspector', 300)
        inspection_logs = kubectl('-n', namespace, 'logs', 'job/inspector', timeout=60).stdout
        for part in ('CONTROLLER', 'RUNTIME'):
            matches = re.findall(r'^OCE_INSPECT_' + part + r'=([A-Za-z0-9+/=]+)$', inspection_logs, re.M)
            if len(matches) != 1 or len(matches[0]) > 4096:
                raise RuntimeError('inspector did not return valid metadata')
            raw = base64.b64decode(matches[0], validate=True)
            item = json.loads(raw)
            expected = digests[part.lower()].split('@', 1)[1]
            if (item.get('Digest') != expected or item.get('Labels', {}).get('org.opencontainers.image.revision') != sha
                    or not isinstance(item.get('Created'), str) or len(item['Created']) > 100):
                raise RuntimeError('inspected image does not match requested revision and digest')
            (Path(os.environ['WORK_DIR']) / ('custom-' + part.lower() + '.inspect.json')).write_text(json.dumps(item))
        result = {'source': 'custom', 'revision': sha, **digests}
        (Path(os.environ['WORK_DIR']) / 'custom-images.json').write_text(json.dumps(result))
    finally:
        try:
            cleanup()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError, RuntimeError):
            phase('cleanup')
            raise


if __name__ == '__main__':
    try:
        {'build': build, 'cleanup': cleanup}[sys.argv[1]]()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, RuntimeError) as exc:
        # Avoid echoing raw kubectl output or credential material into reports.
        print('custom image build or cleanup did not complete', file=sys.stderr)
        sys.exit(1)
