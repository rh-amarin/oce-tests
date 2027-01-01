"""Exercise custom builder scope, cleanup ownership and opt-in metadata."""
import base64
import importlib.util
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('custom_build', root/'scripts/custom-build.py')
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
tmp = tempfile.TemporaryDirectory()
os.environ.update(ISSUE='118', GITHUB_RUN_ID='12345', WORK_DIR=tmp.name)
nonce = 'd'*32
(Path(tmp.name)/'custom-build-owner.json').write_text(json.dumps({'issue':'118','run':'12345','nonce':nonce}))
issue, run, namespace = build.identity()
assert namespace == 'oce-build-12345'
job = build.job_spec(issue, run, namespace, 'a'*40)
pod = job['spec']['template']['spec']
assert pod['automountServiceAccountToken'] is False
assert pod['serviceAccountName'] == 'oce-custom-builder'
assert pod['containers'][0]['securityContext']['privileged'] is True
assert pod['containers'][0]['image'] == build.IMAGE
assert job['spec']['activeDeadlineSeconds'] == 7200
assert pod['containers'][0]['resources']['limits']['ephemeral-storage'] == '35Gi'
assert not any('password' in e['name'].lower() for e in pod['containers'][0]['env'])

calls = []
def fake(*args, **kwargs):
    calls.append(args)
    if args[0] == 'get' and '-o' in args and 'json' in args:
        return SimpleNamespace(returncode=0, stdout=json.dumps({'metadata': {'labels': {'oce-test-run': run, 'oce-test-issue': issue, 'oce-test-owner': nonce}}}))
    return SimpleNamespace(returncode=0, stdout='')
with patch.object(build, 'kubectl', side_effect=fake):
    build.cleanup()
assert any(a[0] == 'delete' and a[2] == namespace for a in calls)

calls.clear()
def foreign(*args, **kwargs):
    calls.append(args)
    return SimpleNamespace(returncode=0, stdout=json.dumps({'metadata': {'labels': {'oce-test-run': 'different', 'oce-test-issue': issue}}}))
with patch.object(build, 'kubectl', side_effect=foreign):
    try:
        build.cleanup()
        raise AssertionError('foreign namespace accepted')
    except RuntimeError:
        pass
assert not any(a[0] == 'delete' for a in calls)
(Path(tmp.name)/'custom-build-owner.json').unlink()
calls.clear()
with patch.object(build, 'kubectl', side_effect=fake):
    try:
        build.cleanup()
        raise AssertionError('namespace without ownership proof accepted')
    except RuntimeError:
        pass
assert not any(a[0] == 'delete' for a in calls)
with patch.dict(os.environ, {'GITHUB_RUN_ID': '123;echo x'}):
    try:
        build.identity()
        raise AssertionError('invalid run accepted')
    except ValueError:
        pass
assert build.failure_category('certificate verification failed private details') == 'tls'
assert build.failure_category('quay.io: denied private details') == 'registry-authorization'
assert build.failure_category('unknown private details') == 'job-failed'
print('Custom build scope and cleanup ownership passed.')

# Simulate a complete build without Kubernetes: secrets are passed as file paths,
# the digests are recorded, and the owned namespace is removed.
secret_dir = Path(tmp.name)/'secrets'
secret_dir.mkdir()
(secret_dir/'username').write_text('robot')
(secret_dir/'password').write_text('private-value')
os.environ['OCE_COMMIT'] = 'a'*40
calls.clear()
real_path = build.Path

def paths(value):
    if str(value) == '/sandbox/trusted/quay-username':
        return secret_dir/'username'
    if str(value) == '/sandbox/trusted/quay-password':
        return secret_dir/'password'
    return real_path(value)

def complete(*args, **kwargs):
    calls.append((args, kwargs))
    if args[:2] == ('-n', namespace) and 'logs' in args:
        if 'job/inspector' in args:
            def entry(part, digit):
                item = {'Digest':'sha256:'+digit*64, 'Created':'2027-01-01T00:00:00Z', 'Labels':{'org.opencontainers.image.revision':'a'*40}}
                return 'OCE_INSPECT_'+part+'='+base64.b64encode(json.dumps(item).encode()).decode()+'\n'
            return SimpleNamespace(returncode=0, stdout=entry('CONTROLLER','b')+entry('RUNTIME','c'))
        return SimpleNamespace(returncode=0, stdout='OCE_BUILD_CONTROLLER=sha256:'+'b'*64+'\nOCE_BUILD_RUNTIME=sha256:'+'c'*64+'\n')
    if args[:2] == ('-n', namespace) and 'job' in args and 'get' in args:
        return SimpleNamespace(returncode=0, stdout=json.dumps({'status':{'succeeded':1}}))
    if args[0] == 'get' and 'json' in args:
        current = json.loads((real_path(tmp.name)/'custom-build-owner.json').read_text())
        return SimpleNamespace(returncode=0, stdout=json.dumps({'metadata':{'labels':{'oce-test-run':run,'oce-test-issue':issue,'oce-test-owner':current['nonce']}}}))
    return SimpleNamespace(returncode=0, stdout='')
with patch.object(build, 'Path', side_effect=paths), patch.object(build, 'kubectl', side_effect=complete), patch.object(build, 'wait_for_owner_ack') as ack:
    build.build()
    ack.assert_called_once()
result = json.loads((real_path(tmp.name)/'custom-images.json').read_text())
assert result['revision'] == 'a'*40 and result['controller'].endswith('b'*64) and result['runtime'].endswith('c'*64)
assert any(a[0][0] == 'delete' and a[0][2] == namespace for a in calls)
assert 'private-value' not in repr(calls)
print('Custom build lifecycle passed.')


# The local wrapper serves only independently checked digests and revision.
import subprocess
env = dict(os.environ, OCE_CUSTOM_INSPECT_DIR=tmp.name, OCE_COMMIT='a'*40)
wrapper = str(root/'scripts/custom-skopeo.sh')
args = ['inspect','--override-os','linux','--override-arch','amd64','--no-tags', 'docker://'+result['controller']]
out = subprocess.check_output([wrapper,*args], env=env, text=True)
assert json.loads(out)['Digest'] == 'sha256:'+'b'*64
bad = dict(env, OCE_COMMIT='f'*40)
assert subprocess.run([wrapper,*args], env=bad, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0
args[-1] = 'docker://quay.io/amarin/oce-tests@sha256:'+'d'*64
assert subprocess.run([wrapper,*args], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0
print('Custom image inspection binding passed.')
