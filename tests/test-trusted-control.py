"""Simulate the protected checkout and isolated Git database without a gateway."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'scripts'))
import trusted_control as control


def git(*args):
    return subprocess.check_output(['git','-c','user.name=Test','-c','user.email=test@example.com',*args],text=True).strip()


def reject(data):
    try:
        control.receive(local,data,True)
    except ValueError:
        return
    raise AssertionError('unsafe evidence accepted')


assert not {'GH_TOKEN','GITHUB_TOKEN','ACTIONS_ID_TOKEN_REQUEST_TOKEN'}.intersection(control.ENV)
os.environ.update(ISSUE='99',GITHUB_RUN_ID='123',OCE_TEST_PREFIX='fs123',
                  KEYCLOAK_URL='https://login.example.com',KEYCLOAK_REALM='sandbox',
                  OCE_TEST_API_URL='https://cluster.example.com:31195')
os.chdir(root)
policy = control.policy(dict(gateway_endpoint='https://gateway.example.com',
                             token_endpoint='https://login.example.com/token'))
assert all(s['host'] != '*' for s in policy['network_policies']['trusted']['endpoints'])
with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    local, work = Path('out'),Path('work')
    local.mkdir()
    work.mkdir()
    git('init','-q')
    Path('install-oce.sh').write_text('v1')
    git('add','install-oce.sh')
    git('commit','-qm','base')
    base = git('rev-parse','HEAD')
    git('bundle','create','source.bundle','HEAD')
    git('init','-q','repo')
    git('-C','repo','fetch','-q','../source.bundle','HEAD')
    git('-C','repo','checkout','-q','--detach','FETCH_HEAD')
    Path('repo/install-oce.sh').write_text('v2')
    git('-C','repo','commit','-qam','candidate')
    sha = git('-C','repo','rev-parse','HEAD')
    state = dict(result='PASS',base_sha=base,candidate_sha=sha,tested_sha=sha,issue='99',prefix='fs123')
    (work/'state.json').write_text(json.dumps(state))
    (work/'trusted-execution').write_text('123')
    (work/'direct-model-ready').touch()
    (work/'owned-install').touch()
    (work/'challenge.sha256').write_text('f'*64)
    (work/'relay.token').write_text('PRIVATE')
    (work/'attempt-1.log').write_text('PRIVATE')
    assert 'state.json' not in control.snapshot(work,False)
    data = control.snapshot(work,True)
    assert 'PRIVATE' not in json.dumps(data)
    reject(dict(data,**{'../outside':'no'}))
    reject(dict(data,**{'trusted-execution':'456'}))
    reject(dict(data,**{'state.json':json.dumps(dict(state,tested_sha=base))}))
    reject(dict(data,**{'challenge.sha256':''}))
    control.receive(local,data.copy(),True)
    assert git('show',sha+':install-oce.sh') == 'v2' and git('rev-parse','HEAD') == base
    def answer(value):
        assert (work/'request').exists()
        (work/(value+'-'+(work/'request').read_text())).touch()
    for flag in ['ok','deny']:
        with patch.object(control.time,'sleep',side_effect=lambda _:answer(flag)):
            assert control.request_task(work,'provision') == (flag == 'ok')
    assert not (work/'request').exists()
    os.chdir(root)
print('Trusted job authorization, candidate transport and evidence checks passed.')

# Simulate fixed launch requests using the real request and reply file contract.
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    (work/'input').mkdir()
    for name in control.INPUT:
        (work/'input'/name).write_text('input')
    sha = git('rev-parse','HEAD')
    os.environ.update(OCE_ATTEMPT='1',OCE_CANDIDATE_SHA=sha,GH_TOKEN='PRIVATE')
    (work/'gate-token').write_text('PRIVATE')
    assert control.request_task(work,'refresh')
    def simulate(_):
        nonce = (work/'request').read_text()
        payload = (work/(nonce+'.json')).read_text()
        assert 'PRIVATE' not in payload and json.loads(payload)['sha']==sha
        reply = work/nonce
        reply.mkdir()
        (reply/'install-phase').write_text('sandbox-cleanup')
        (reply/'agent-result.json').write_text('result')
        (reply/'exit').write_text('0')
        (work/('ok-'+nonce)).touch()
    with patch.object(control.time,'sleep',side_effect=simulate):
        assert control.request_task(work,'install')
    assert (work/'agent-result.json').read_text()=='result'
    assert 'gate-token' not in control.snapshot(work,False)
print('Fixed launch request and read-only credential isolation passed.')
