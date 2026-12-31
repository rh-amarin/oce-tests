"""Small, fixed file interface between Actions and the trusted OpenShell job."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
import secrets

# No environment dump, raw logs, sandbox output, credential directories or hooks.
LIVE = ('owned-install', 'install-phase', 'rounds.tsv', 'run-dir/keycloak/client.json',
        'relay.json', 'run-dir/agent-diagnostic-phase', 'request', 'native-phase', 'trusted-phase')
FINAL = LIVE + ('state.json', 'cleanup.json', 'versions.json', 'candidates.tsv',
                'verification.tsv', 'verification-repaired', 'challenge.sha256',
                'direct-model-ready', 'fixes.jsonl', 'trusted-execution')
ENV = ('ISSUE', 'REPOSITORY', 'OCE_TEST_PREFIX', 'GITHUB_RUN_ID', 'OCE_CHANNEL',
       'OCE_COMMIT', 'ENVOY_VERSION', 'OCE_PLANT_BUG', 'OCE_VERIFY_FIXTURE',
       'OCE_SSO_USERS', 'OCE_TEST_API_URL', 'KEYCLOAK_URL', 'KEYCLOAK_REALM',
       'KEYCLOAK_ADMIN_CLIENT_ID', 'KEYCLOAK_ADMIN_CLIENT_SECRET')


def policy(credential):
    endpoints = []
    for address in [os.environ['OCE_TEST_API_URL'], os.environ['KEYCLOAK_URL'],
                    'https://github.com', 'https://api.github.com', 'https://ghcr.io',
                    'https://pkg-containers.githubusercontent.com',
                    'https://api.enmaas.devshift.net']:
        url = urlsplit(address)
        if url.scheme != 'https' or not re.fullmatch('[a-z0-9.-]+', url.hostname or ''):
            raise ValueError('invalid endpoint')
        endpoint = dict(host=url.hostname, port=url.port or 443)
        if endpoint not in endpoints:
            endpoints.append(endpoint)
    # Same OpenShift ingress as installer B, for API and repair health checks.
    for line in Path('.fullsend/policies/oce-install.yaml').read_text().splitlines():
        if 'containers.appdomain.cloud' in line:
            endpoints.append(dict(host=line.split('"')[1], port=443))
    return dict(version=1, filesystem_policy=dict(include_workdir=True,
                read_only=['/bin','/usr','/lib','/proc','/dev/urandom','/app','/etc','/var/log'],
                read_write=['/sandbox','/tmp','/dev/null']), landlock=dict(compatibility='best_effort'),
                network_policies=dict(trusted=dict(endpoints=endpoints, binaries=[
                    dict(path='**/'+binary) for binary in ('git','git-remote-https','curl','skopeo',
                    'kubectl','helm','python3*','gh','getent','node')])))


INPUT = ('gateway.json', 'oidc.json', 'callback-ca.pem')
PINS = ('OCE_COMMIT','OCE_CONTROLLER_IMAGE','OCE_RUNTIME_IMAGE','OCE_EXCLUDED_CIDRS','OCE_GATEWAY_IP')


def candidate_pack(repo, base, sha):
    if not re.fullmatch('[a-f0-9]{40}', sha):
        raise ValueError
    pack = subprocess.check_output(['git', '-C', str(repo), 'pack-objects', '--stdout', '--revs'],
                                   input=(sha+'\n^'+base+'\n').encode())
    return base64.b64encode(pack).decode()


def request_task(work, operation):
    # The job chooses a fixed sandbox operation. Never send a command line.
    nonce = operation + '-' + secrets.token_hex(16)
    request = work / 'request'
    payload = work / (nonce + '.json')
    reply = work / nonce
    if operation == 'refresh':
        token = work / 'gate-token'
        if token.exists() and time.time() - token.stat().st_mtime < 2400:
            return True
    if operation in ('install', 'repair'):
        task = dict(attempt=os.environ['OCE_ATTEMPT'], sha=os.environ['OCE_CANDIDATE_SHA'])
        if operation == 'install':
            base = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
            if task['sha'] != base:
                task['pack'] = candidate_pack('.',base,task['sha'])
            task['inputs'] = {name:(work/'input'/name).read_text() for name in INPUT}
            task['pins'] = {key:os.environ.get(key,'') for key in PINS}
        else:
            task['failure'] = (work/'fix'/('round-'+task['attempt'])/'input/log.txt').read_text()
            task['host'] = os.environ['OCE_INFERENCE_PROXY_HOST']
            task['token'] = (work/'relay.token').read_text()
        payload.write_text(json.dumps(task))
    request.write_text(nonce)
    try:
        for _ in range({'install':1650, 'repair':225}.get(operation,90)):
            if (work / ('ok-' + nonce)).exists():
                if operation == 'refresh':
                    (reply/'gate-token').replace(token)
                    os.utime(token)
                elif operation == 'install':
                    (reply/'install-phase').replace(work/'install-phase')
                    if (reply/'agent-result.json').exists():
                        (reply/'agent-result.json').replace(work/'agent-result.json')
                    return (reply/'exit').read_text() == '0'
                elif operation == 'repair':
                    (reply/'native-phase').replace(work/'native-phase')
                    if not (reply/'decision').is_file():
                        return False
                    (reply/'decision').replace(work/'decision')
                return True
            if (work / ('deny-' + nonce)).exists():
                return False
            time.sleep(2)
        return False
    finally:
        request.unlink(missing_ok=True)
        payload.unlink(missing_ok=True)


def dispatch(work, op, reply, task):
    # Runner transport for exactly two fixed OpenShell clients. No candidate
    # shell code, verifier, prompt interpretation or patch application here.
    attempt, sha = task['attempt'], task['sha']
    if attempt not in ('1','2','3') or not re.fullmatch('[a-f0-9]{40}',sha):
        raise ValueError
    run = os.environ['GITHUB_RUN_ID']
    env = dict(os.environ, OCE_ATTEMPT=attempt, OCE_CANDIDATE_SHA=sha)
    for key in ('GH_TOKEN','KEYCLOAK_ADMIN_CLIENT_SECRET','OCE_AGENT_APP_KEY'):
        env.pop(key,None)
    if op == 'install':
        if 'pack' in task:
            subprocess.run(['git','index-pack','--stdin','--strict'], check=True,
                           input=base64.b64decode(task['pack'],validate=True), stdout=subprocess.DEVNULL)
        inputs = reply.parent / ('installer-'+attempt)
        inputs.mkdir()
        for name in INPUT:
            (inputs/name).write_text(task['inputs'][name])
        env.update({key: task['pins'][key] for key in PINS})
        gwdir = Path(env['OCE_TEST_GW_DIR'])
        gw = (gwdir/'name').read_text().strip()
        env.update(OCE_INSTALL_INPUT=str(inputs), OCE_INSTALL_OUTPUT=str(reply/'agent-result.json'),
                   OCE_PREFIX=env['OCE_TEST_PREFIX'],OCE_EXEC_GATEWAY=gw,OCE_EXEC_NAME=f'oce-a-{run}-{attempt}')
        renew = subprocess.Popen([sys.executable,'-I','scripts/hosted/gateway_login.py',
                                  '--gateway',gw,'--gateway-file',str(gwdir/'gateway.json'),'--loop','100'],env=env)
        try:
            rc = subprocess.call(['timeout','-k','10','3150','bash','scripts/sandbox-execute.sh'],env=env)
        finally:
            renew.terminate()
            renew.wait(timeout=45)
        (reply/'exit').write_text(str(rc))
        (reply/'install-phase').write_text((work/'install-phase').read_text())
    elif op == 'repair':
        directory = reply.parent / ('repair-'+attempt)
        repo = directory/'input/repo'
        repo.mkdir(parents=True)
        (repo/'install-oce.sh').write_bytes(subprocess.check_output(['git','show',sha+':install-oce.sh']))
        (directory/'input/log.txt').write_text(task['failure'])
        (directory/'relay.token').write_text(task['token'])
        env.update(WORK_DIR=str(directory),OCE_INFERENCE_PROXY_HOST=task['host'],
                   OCE_DECISION_FILE=str(reply/'decision'))
        try:
            rc = subprocess.call(['timeout','-k','10','400','bash','scripts/native-agent.sh','fix',str(directory)],env=env)
            if rc:
                (reply/'decision').unlink(missing_ok=True)
            (reply/'native-phase').write_text((directory/'native-phase').read_text())
        finally:
            (directory/'relay.token').unlink(missing_ok=True)
    else:
        raise ValueError


def snapshot(work, final):
    data = {}
    for name in FINAL if final else LIVE:
        path = work / name
        if path.is_file() and not path.is_symlink() and path.stat().st_size < 65536:
            data[name] = path.read_text()
    if final and 'state.json' in data:
        state = json.loads(data['state.json'])
        if state['result'] != 'PASS':
            log = work / ('attempt-%d.log' % state['rounds'])
            if log.is_file():
                text = log.read_text(errors='replace')[-8192:]
                for pattern,code in [('command not found|No such file','tool or file missing'),
                        ('[Ff]orbidden|[Pp]ermission denied|[Uu]nauthorized','permission'),
                        ('[Tt]imed out|[Tt]imeout','timeout'),('certificate|TLS','TLS'),
                        ('failed to connect|[Cc]onnection refused|cannot reach','network'),
                        ('[Pp]olicy','policy'),('HTTP [45][0-9][0-9]','HTTP error')]:
                    if re.search(pattern,text):
                        state['reason'] += ' (' + code + ')'
                        data['state.json'] = json.dumps(state)
                        break
    if final and 'state.json' in data:
        state = json.loads(data['state.json'])
        if state['result'] == 'PASS' and state['candidate_sha'] != state['base_sha']:
            sha = state['candidate_sha']
            data['pack'] = candidate_pack(work.parent/'repo',state['base_sha'],sha)
    return data


def receive(work, data, final):
    allowed = FINAL if final else LIVE
    pack = data.pop('pack', None) if final else None
    if set(data).difference(allowed) or any(not isinstance(v,str) or len(v)>65536 for v in data.values()):
        raise ValueError
    if final:
        state = json.loads(data['state.json'])
        base = subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip()
        if (state['base_sha'], state['issue'], state['prefix']) != (
                base, os.environ['ISSUE'], os.environ['OCE_TEST_PREFIX']):
            raise ValueError
        if state['result'] == 'PASS':
            sha = state['candidate_sha']
            if (state['tested_sha'] != sha or not re.fullmatch('[a-f0-9]{40}', sha)
                    or data.get('trusted-execution','').strip() != os.environ['GITHUB_RUN_ID']
                    or 'direct-model-ready' not in data or 'owned-install' not in data
                    or not re.fullmatch('[a-f0-9]{64}', data.get('challenge.sha256','').strip())):
                raise ValueError
            if sha != base:
                subprocess.run(['git','index-pack','--stdin','--strict'], check=True,
                               input=base64.b64decode(pack,validate=True), stdout=subprocess.DEVNULL)
                subprocess.run(['git','merge-base','--is-ancestor',base,sha],check=True)
                files = subprocess.check_output(['git','diff','--no-renames','--name-only',base,sha],text=True)
                if files != 'install-oce.sh\n' and not (os.getenv('OCE_PLANT_BUG')=='yes' and not files):
                    raise ValueError
    # Recovery metadata must never redirect privileged cleanup to a different host.
    key = 'run-dir/keycloak/client.json'
    if key in data:
        client = json.loads(data[key])
        if (client['url'].rstrip('/') != os.environ['KEYCLOAK_URL'].rstrip('/')
                or client['realm'] != os.environ['KEYCLOAK_REALM']
                or client['clientId'] != 'oce-test-' + os.environ['OCE_TEST_PREFIX']
                or client['mode'] != 'admin' or not re.fullmatch('[a-zA-Z0-9-]+',client['uuid'])):
            raise ValueError
    for name in allowed:
        dest = work / name
        if name in data:
            dest.parent.mkdir(parents=True,exist_ok=True)
            tmp = dest.with_suffix('.incoming')
            tmp.write_text(data[name])
            tmp.replace(dest)
        elif name in LIVE:
            dest.unlink(missing_ok=True)


if __name__ == '__main__':
    mode = sys.argv[1]
    work = Path(os.environ['WORK_DIR'])
    if mode == 'stage':
        root = Path(sys.argv[2])
        (root/'environment').write_text(''.join(f'{k}={os.environ.get(k,"")}\0' for k in ENV))
        print(json.dumps(policy(json.loads((root/'sa.json').read_text())['credential'])))
    elif mode == 'dispatch':
        dispatch(work,sys.argv[2],Path(sys.argv[3]),json.load(sys.stdin))
    elif mode in ('refresh','provision','revoke','install','repair'):
        sys.exit(0 if request_task(work, mode) else 1)
    elif mode == 'snapshot':
        print(json.dumps(snapshot(work,sys.argv[2]=='final')))
    elif mode == 'receive':
        receive(work, json.load(sys.stdin), sys.argv[2]=='final')
