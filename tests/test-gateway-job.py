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
