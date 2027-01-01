"""Verify the OpenShift client can reconstruct the exact Git checkout offline."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'scripts'))
import gateway_job as job

def git(*args):
    return subprocess.check_output(['git','-c','user.name=Test','-c','user.email=test@example.com',*args],text=True).strip()

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    git('init','-q')
    Path('install-oce.sh').write_text('v1')
    git('add','install-oce.sh')
    git('commit','-qm','first')
    Path('trusted').write_text('test')
    git('add','trusted')
    git('commit','-qm','protected')
    base = git('rev-parse','HEAD')
    Path('install-oce.sh').write_text('v2')
    git('commit','-qam','candidate')
    sha = git('rev-parse','HEAD')
    for candidate in (base,sha):
        objects = job.pack(base,candidate)
        git('init','-q',candidate)
        subprocess.run(['git','-C',candidate,'unpack-objects'],input=objects,check=True)
        Path(candidate,'.git/shallow').write_text(base+'\n')
        git('-C',candidate,'checkout','-q','--detach',base)
        git('-C',candidate,'merge-base','--is-ancestor',base,candidate)
        assert Path(candidate,'install-oce.sh').read_text()=='v1'
        assert git('-C',candidate,'show',candidate+':install-oce.sh')==('v1' if candidate==base else 'v2')
    os.chdir(root)
pod=job.manifest('test','install',90)['spec']['template']['spec']
assert not pod['automountServiceAccountToken']
assert all('@sha256:' in c['image'] for c in pod['initContainers']+pod['containers'])
assert not set(job.ENV).intersection({'GH_TOKEN','GITHUB_TOKEN','OCE_AGENT_APP_KEY','ENMAAS_API_KEY','SA_FILE','KUBECONFIG'})
with tempfile.TemporaryDirectory() as tmp:
    handle=Path(tmp)/'owner'
    handle.write_text('{"name":"fs1-cli-install-1","uid":"abc"}')
    with patch.object(job.cluster,'namespace',return_value='abc') as ns:
        try:
            job.remove(handle,'fs2')
        except ValueError:
            pass
        else:
            raise AssertionError
        ns.assert_not_called()
print('Gateway job transport, identity and cleanup checks passed.')

# Kubernetes projects mounted Secret keys through symlinks. Only these three
# materialized, public inputs may be handed to the installer launcher.
with tempfile.TemporaryDirectory() as tmp:
    path=Path(tmp)
    (path/'data').mkdir()
    public=['gateway.json','oidc.json','callback-ca.pem']
    for name in public+['installer','environment']:
        (path/'data'/name).write_text(name)
        (path/name).symlink_to('data/'+name)
    client=(root/'scripts/gateway-client.sh').read_text()
    stage=client[client.index('  export OCE_INSTALL_INPUT='):client.index('  export OCE_PREFIX=')]
    subprocess.run(['bash','-eu','-c',stage.replace('/task/','$WORK_DIR/')],env=dict(os.environ,WORK_DIR=tmp),check=True)
    inputs=list((path/'input').iterdir())
    assert sorted(x.name for x in inputs)==sorted(public)
    assert all(not x.is_symlink() and x.read_text()==x.name for x in inputs)

# Custom image metadata is carried only for an explicitly opted-in install.
with tempfile.TemporaryDirectory() as tmp:
    path=Path(tmp)
    (path/'data').mkdir()
    public=['gateway.json','oidc.json','callback-ca.pem']
    custom=['custom-images.json','custom-controller.inspect.json','custom-runtime.inspect.json']
    for name in public+custom:
        (path/'data'/name).write_text(name)
        (path/name).symlink_to('data/'+name)
    client=(root/'scripts/gateway-client.sh').read_text()
    stage=client[client.index('  export OCE_INSTALL_INPUT='):client.index('  export OCE_PREFIX=')]
    subprocess.run(['bash','-eu','-c',stage.replace('/task/','$WORK_DIR/')],
                   env=dict(os.environ,WORK_DIR=tmp,OCE_CUSTOM_BUILD='yes'),check=True)
    inputs=list((path/'input').iterdir())
    assert sorted(x.name for x in inputs)==sorted(public+custom)
    assert all(not x.is_symlink() and x.read_text()==x.name for x in inputs)

# The D-to-CLI Job transfer includes only the three public inspection files
# when the issue explicitly opts in, and never includes registry credentials.
with tempfile.TemporaryDirectory() as tmp:
    import base64
    path=Path(tmp)
    (path/'input').mkdir()
    names=['gateway.json','oidc.json','callback-ca.pem','custom-images.json',
           'custom-controller.inspect.json','custom-runtime.inspect.json']
    for name in names:
        (path/'input'/name).write_text(name)
    (path/'installer-token').write_text('installer-token')
    with patch.dict(os.environ, {'OCE_CUSTOM_BUILD':'yes','OCE_CANDIDATE_SHA':'a'*40}), \
         patch.object(job.subprocess, 'check_output', return_value='a'*40), \
         patch.object(job, 'pack', return_value=b'pack'):
        data=job.inputs(path,'install','gateway')
    for name in names:
        assert base64.b64decode(data[name]).decode()==name
    assert 'quay-password' not in data and 'quay-username' not in data
    with patch.dict(os.environ, {'OCE_CUSTOM_BUILD':'no','OCE_CANDIDATE_SHA':'a'*40}), \
         patch.object(job.subprocess, 'check_output', return_value='a'*40), \
         patch.object(job, 'pack', return_value=b'pack'):
        data=job.inputs(path,'install','gateway')
    assert not any(name in data for name in names[3:])

# Exercise the launcher from a reconstructed checkout on a minimal CLI image.
with tempfile.TemporaryDirectory() as tmp:
    target=Path(tmp)/'repo'
    sha=git('rev-parse','HEAD')
    git('init','-q',str(target))
    subprocess.run(['git','-C',str(target),'unpack-objects'],input=job.pack(sha,sha),check=True)
    (target/'.git/shallow').write_text(sha+'\n')
    git('-C',str(target),'checkout','-q','--detach',sha)
    for name in public:
        (Path(tmp)/name).write_text('fixture')
    for tool,body in [('shasum','exit 127'),('openshell',"""case "$*" in
      *"sandbox list"*) echo '{"sandboxes":[]}' ;;
      *"sandbox exec"*) echo 'OCE installation: PASS' ;;
    esac""")]:
        exe=Path(tmp)/tool
        exe.write_text('#!/bin/sh\n'+body+'\n')
        exe.chmod(0o700)
    env=dict(os.environ,PATH=tmp+':'+os.environ['PATH'],OCE_INSTALL_INPUT=tmp,OCE_INSTALL_OUTPUT=tmp+'/result',
             OCE_EXEC_GATEWAY='test',OCE_EXEC_NAME='oce-a-123-1',OCE_PREFIX='fs123',OCE_GATEWAY_IP='192.0.2.1',
             OCE_TEST_API_URL='https://example.invalid',OCE_CANDIDATE_SHA=sha,WORK_DIR=tmp)
    subprocess.run(['bash','scripts/sandbox-execute.sh'],cwd=target,check=True,env=env)
    assert sha in (Path(tmp)/'result').read_text()
