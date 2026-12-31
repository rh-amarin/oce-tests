"""Exercise the native agent's trust boundary without credentials."""
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'scripts'))
import native_agent as agent
import gate

label = 'oce/native'
issue = {'state': 'open', 'labels': [label]}
events = [{'event': 'labeled', 'label': {'name': label}, 'actor': {'type': 'User', 'login': 'writer'}}]
write = lambda _: {'user': {'permissions': {'push': True}}}
assert gate.decide(issue, events, write, label)[0] is None
assert gate.decide(issue, events, write, 'agent/oce-test')[0]
assert gate.decide(issue, events, lambda _: {}, label)[0]
assert gate.decide(issue, events, write, label, [{'merged_at': None}])[0]
events[0]['actor']['type'] = 'Bot'
assert gate.decide(issue, events, write, label)[0]
events[0]['actor']['type'] = 'User'
issue['labels'].append('agent/oce-test')
assert gate.decide(issue, events, write, label)[0]

with tempfile.TemporaryDirectory() as temp:
    d = Path(temp)
    repo = d / 'input/repo'
    repo.mkdir(parents=True)
    (d / 'out').mkdir()
    installer = repo / 'install-oce.sh'
    original = (root / 'install-oce.sh').read_bytes()
    installer.write_bytes(original)
    installer.chmod(0o755)
    subprocess.run(['git', 'apply', str(root / 'tests/fixtures/planted-bug.patch')], cwd=repo, check=True)
    failure = 'Installer failed at the render stage. Failure category: missing-resource. PRIVATE'
    (d / 'input/log.txt').write_text(failure)
    source = installer.read_text()

    def model(prompt):
        assert 'postgress' in prompt and 'PRIVATE' not in prompt
        return {'action': 'repair', 'old': 'get svc postgress', 'new': 'get svc postgres'}

    def unexpected_call(_):
        raise AssertionError('unexpected inference before an eligible installation failure')

    for diagnostic in ('', 'setup failed', failure.replace('missing-resource', 'permission')):
        assert agent.decide(source, diagnostic, unexpected_call) == {'action': 'stop'}
    for bad in (True, '', 'not in source', 'postgres', None, 'x\ny'):
        response = {'action': 'repair', 'old': bad, 'new': 'replacement'}
        assert agent.decide(source, failure, lambda _: response)['action'] == 'stop'
        agent.patch(d, response)
        assert not (d / 'out/patch.diff').exists()
    decision = agent.decide(source, failure, model)
    agent.patch(d, decision)
    patch = d / 'out/patch.diff'
    subprocess.run(['bash', str(root / 'scripts/guard-patch.sh'), str(patch)], cwd=repo, check=True)
    subprocess.run(['git', 'apply', str(patch)], cwd=repo, check=True)
    assert installer.read_bytes() == original
print('Native authorization, inference minimization and fixture restoration passed.')

# Exercise the real sandbox launcher with a simulated CLI and no cloud credentials.
import os
import shutil
with tempfile.TemporaryDirectory() as temp:
    d = Path(temp)
    (d / 'scripts/hosted').mkdir(parents=True)
    (d / 'scripts/hosted/gateway_login.py').touch()
    (d / 'policies').mkdir()
    shutil.copy(root / 'policies/installer-image', d / 'policies')
    for filename in ('native-agent.sh', 'native_agent.py'):
        shutil.copy(root / 'scripts' / filename, d / 'scripts')
    (d / 'name').write_text('test-gateway')
    (d / 'relay.token').write_text('temporary')
    cli = d / 'openshell'
    cli.write_text("""#!/bin/bash
case "$6" in
  create) [ "${#8}" -le 19 ] || exit 1
          [[ "$*" == *--no-auto-providers* ]] && [[ "$*" != *" --provider "* ]] || exit 1 ;;
  upload) test -s "$9/token" && test -s "$9/source" && test -s "$9/failure" ;;
  exec) echo '{"action":"repair","old":"get svc postgress","new":"get svc postgres"}' ;;
  delete) touch "$WORK_DIR/deleted" ;;
  *) exit 1 ;;
esac
""")
    cli.chmod(0o755)
    env = dict(PATH=str(d) + ':' + os.environ['PATH'], WORK_DIR=temp, OCE_TEST_GW_DIR=temp,
               OCE_INFERENCE_PROXY_HOST='oce-relay-0123456789abcdef.example.test',
               GITHUB_RUN_ID='52806060639', OCE_ATTEMPT='1')
    launch = ['bash', str(d / 'scripts/native-agent.sh')]
    assert subprocess.run(launch + ['run'], env=env).returncode == 2
    assert not (d / 'native-phase').exists()
    (d / 'input/repo').mkdir(parents=True)
    (d / 'out').mkdir()
    (d / 'input/repo/install-oce.sh').write_text(source)
    (d / 'input/log.txt').write_text(failure)
    subprocess.run(launch + ['fix', str(d)], env=env, check=True)
    assert 'get svc postgres ' in (d / 'out/patch.diff').read_text()
    assert (d / 'deleted').exists()

import json
import native_verification as verify

provider = {'baseUrl': 'https://api.enmaas.devshift.net/v1', 'protocol': 'openai-responses'}
document = {'drivers': {'compute': {'configuration': {'runtime': {'modelProvider': provider}}}}}
assert verify.model_status(document) == 'ok'
provider['baseUrl'] += '1'
assert verify.model_status(document) == 'model-config'
for bad_phase in ('verify-deployments', 'model-source', 'verify-model', 'identity'):
    assert not verify.diagnosis(bad_phase, {}, root)
for code in ('AGENT_GATEWAY_UNAVAILABLE', 'RUNTIME_AUTHENTICATION_FAILED', 'REVISION_IMAGE_PULL_FAILED'):
    assert not verify.diagnosis('agent', {'deployment_status':'failed','deployment_code':code}, root)
assert verify.diagnosis('agent', {'provision_status':'failed', 'provision_code':'COMPUTE_DRIVER_MISMATCH'}, root)
with tempfile.TemporaryDirectory() as temp:
    d = Path(temp)
    turn = d / 'agent-result.json'
    turn.write_text(json.dumps({'outcome': {'status':'ok','terminalReply':{'text':'private reply'}}}))
    assert verify.diagnosis('verify-agent', {}, d) == 'challenge-mismatch'
    assert verify.diagnosis('agent', {'phase':'verify_reply'}, d) == 'readiness-mismatch'
    turn.write_text(json.dumps({'outcome': {'status':'error','terminalReply':{'text':'private error'}}}))
    assert not verify.diagnosis('verify-agent', {}, d)
    form = d / 'issue'
    form.write_text('### Planted test bug\n\nverification\n')
    env = subprocess.check_output([sys.executable, '-I', str(root/'scripts/parse-issue.py'), str(form)], text=True)
    assert 'OCE_PLANT_BUG=yes' in env and 'OCE_VERIFY_FIXTURE=yes' in env
    bad = original.decode().replace('$model_host/v1"', '$model_host/v11"', 1)
    def repair(prompt):
        assert 'Step 02 returned success' in prompt and 'stage_model' in prompt
        return {'action':'repair','old':'$model_host/v11','new':'$model_host/v1'}
    edit = agent.decide(bad, 'Verification failed: model-config\n', repair)
    assert bad.replace(edit['old'],edit['new']).encode() == original
    for target in ('stage_agent() {', 'agent answered the challenge', 'model_source_body() {'):
        assert not agent.safe_edit(bad, dict(edit, old=target))
