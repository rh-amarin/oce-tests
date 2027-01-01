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
LIVE = ('owned-install', 'install-phase', 'rounds.tsv', 'custom-build-owner.json', 'run-dir/keycloak/client.json',
        'relay.json', 'cli-owner.json', 'cli-phase', 'run-dir/agent-diagnostic-phase', 'request', 'native-phase', 'trusted-phase', 'trusted-exit')
FINAL = LIVE + ('state.json', 'cleanup.json', 'versions.json', 'candidates.tsv',
                'verification.tsv', 'verification-repaired', 'challenge.sha256',
                'direct-model-ready', 'usage.jsonl', 'fixes.jsonl', 'trusted-execution', 'custom-images.json')
ENV = ('ISSUE', 'REPOSITORY', 'OCE_TEST_PREFIX', 'GITHUB_RUN_ID', 'OCE_CHANNEL',
       'OCE_COMMIT', 'OCE_CUSTOM_BUILD', 'ENVOY_VERSION', 'OCE_PLANT_BUG', 'OCE_VERIFY_FIXTURE',
       'OCE_SSO_USERS', 'OCE_TEST_API_URL', 'KEYCLOAK_URL', 'KEYCLOAK_REALM',
       'KEYCLOAK_ADMIN_CLIENT_ID', 'KEYCLOAK_ADMIN_CLIENT_SECRET')


def policy(token_endpoint):
    endpoints = []
    for address in [token_endpoint,os.environ['OCE_TEST_API_URL'], os.environ['KEYCLOAK_URL'],
                    'https://github.com', 'https://api.github.com', 'https://ghcr.io', 'https://quay.io',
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


def candidate_pack(repo, base, sha):
    if not re.fullmatch('[a-f0-9]{40}', sha):
        raise ValueError
    pack = subprocess.check_output(['git', '-C', str(repo), 'pack-objects', '--stdout', '--revs'],
                                   input=(sha+'\n^'+base+'\n').encode())
    return base64.b64encode(pack).decode()


def refresh(work):
    token = work / 'gate-token'
    if token.exists() and time.time() - token.stat().st_mtime < 2400:
        return True
    nonce = 'refresh-' + secrets.token_hex(16)
    request = work / 'request'
    request.write_text(nonce)
    try:
        for _ in range(90):
            if (work / ('ok-' + nonce)).exists():
                (work/nonce/'gate-token').replace(token)
                os.utime(token)
                return True
            if (work / ('deny-' + nonce)).exists():
                return False
            time.sleep(2)
        return False
    finally:
        request.unlink(missing_ok=True)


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
                for pattern,code in [('[Mm]anifest unknown|[Mm]anifest [Nn]ot [Ff]ound', 'image manifest not found'),
                        ('command not found|No such file','tool or file missing'),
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
    if 'custom-build-owner.json' in data:
        owner = json.loads(data['custom-build-owner.json'])
        if (os.environ.get('OCE_CUSTOM_BUILD') != 'yes' or owner.get('run') != os.environ['GITHUB_RUN_ID']
                or owner.get('issue') != os.environ['ISSUE']
                or not re.fullmatch('[a-f0-9]{32}', owner.get('nonce', ''))):
            raise ValueError('invalid builder cleanup ownership')
    if final and 'custom-images.json' in data:
        images = json.loads(data['custom-images.json'])
        requested = os.environ.get('OCE_COMMIT', '')
        if (os.environ.get('OCE_CUSTOM_BUILD') != 'yes' or images.get('source') != 'custom'
                or not re.fullmatch('[a-f0-9]{7,40}', requested)
                or not re.fullmatch('[a-f0-9]{40}', images.get('revision', ''))
                or not images['revision'].startswith(requested)
                or any(not re.fullmatch(r'quay[.]io/amarin/oce-tests@sha256:[a-f0-9]{64}', images.get(k, ''))
                       for k in ('controller', 'runtime'))):
            raise ValueError('invalid custom image evidence')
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
        print(json.dumps(policy(json.loads((root/'sa.json').read_text())['credential']['token_endpoint'])))
    elif mode == 'refresh':
        sys.exit(0 if refresh(work) else 1)
    elif mode == 'snapshot':
        print(json.dumps(snapshot(work,sys.argv[2]=='final')))
    elif mode == 'receive':
        receive(work, json.load(sys.stdin), sys.argv[2]=='final')
