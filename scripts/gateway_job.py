"""Trusted OpenShell uses a disposable, unprivileged OpenShift Job for gateway gRPC."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_relay as cluster
import sa_login

ROOT = Path(__file__).resolve().parent.parent
CLI = 'quay.io/opendatahub/odh-openshell-cli@sha256:25156f8cd553185f9b39f0f3a648bb729dfd2858d6ea636575cf43dd1a539dc9'
ENV = ('GITHUB_RUN_ID', 'OCE_ATTEMPT', 'OCE_CANDIDATE_SHA', 'OCE_TEST_API_URL',
       'OCE_GATEWAY_IP', 'OCE_TEST_PREFIX', 'OCE_CHANNEL', 'OCE_COMMIT', 'OCE_CUSTOM_BUILD', 'OCE_CONTROLLER_IMAGE',
       'OCE_RUNTIME_IMAGE', 'OCE_EXCLUDED_CIDRS', 'ENVOY_VERSION', 'KEYCLOAK_URL', 'KEYCLOAK_REALM',
       'OCE_PLANT_BUG')


def pack(base, sha):
    # Transfer only the protected tree and exact candidate lineage. The job
    # checks out the protected tree, and only installer sandbox B runs edits.
    if not re.fullmatch('[a-f0-9]{40}', sha):
        raise ValueError
    subprocess.run(['git','merge-base','--is-ancestor',base,sha],check=True)
    objects = subprocess.check_output(['git','rev-list','--objects',sha,'^'+base,'--'])
    tree = subprocess.check_output(['git','rev-list','--objects',base+'^{tree}'])
    return subprocess.check_output(['git','pack-objects','--stdout'],input=base.encode()+b'\n'+tree+objects)


def manifest(ns, operation, limit):
    protected = dict(allowPrivilegeEscalation=False,capabilities={'drop':['ALL']},runAsNonRoot=True,
                     seccompProfile={'type':'RuntimeDefault'})
    tools = dict(name='bin',mountPath='/tools')
    init = dict(name='cli', image=CLI, command=['/bin/sh','-ec','cp /usr/local/bin/openshell /tools/openshell'],
                securityContext=protected,volumeMounts=[tools])
    main = dict(name='launch',image=(ROOT/'policies/installer-image').read_text().strip(),
                command=['bash','/task/launch',operation],securityContext=protected,
                volumeMounts=[tools]+[dict(name=k,mountPath='/'+k,readOnly=True) for k in ('task','login')])
    spec = dict(restartPolicy='Never',automountServiceAccountToken=False,initContainers=[init],containers=[main],
                volumes=[dict(name='bin',emptyDir={})]+[dict(name=k,secret={'secretName':k}) for k in ('task','login')])
    return dict(apiVersion='batch/v1',kind='Job',metadata=dict(name='launch',namespace=ns),
                spec=dict(backoffLimit=0,activeDeadlineSeconds=limit,template=dict(spec=spec)))


def refresh(ns, gw, first):
    sa_login.login(os.environ['SA_FILE'],gw)
    folder = Path.home()/'.config/openshell/gateways'/gw
    data = {n:base64.b64encode((folder/n).read_bytes()).decode() for n in ('metadata.json','oidc_token.json')}
    if first:
        cluster.create(dict(apiVersion='v1',kind='Secret',metadata=dict(namespace=ns,name='login'),data=data))
    else:
        cluster.k('-n',ns,'patch','secret','login','--type=merge','--patch-file=/dev/stdin',
                  data=json.dumps(dict(data=data)).encode())


def inputs(work, op, gw):
    base = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    env = {key:os.environ.get(key,'') for key in ENV}
    files = {'launch':(ROOT/'scripts/gateway-client.sh').read_bytes(),
             'objects':pack(base,env['OCE_CANDIDATE_SHA']), 'base':base.encode(),'name':gw.encode()}
    if op == 'install':
        for name in ('gateway.json','oidc.json','callback-ca.pem'):
            files[name] = (work/'input'/name).read_bytes()
        if env['OCE_CUSTOM_BUILD'] == 'yes':
            for name in ('custom-images.json','custom-controller.inspect.json','custom-runtime.inspect.json'):
                path = work/'input'/name
                if not path.is_file() or path.is_symlink() or path.stat().st_size >= 4096:
                    raise ValueError('invalid custom image metadata')
                files[name] = path.read_bytes()
        files['installer'] = (work/'installer-token').read_bytes()
    else:
        env['OCE_INFERENCE_PROXY_HOST'] = os.environ['OCE_INFERENCE_PROXY_HOST']
        files['diagnosis'] = (work/'fix'/('round-'+env['OCE_ATTEMPT'])/'input/log.txt').read_bytes()
        files['relay.token'] = (work/'relay.token').read_bytes()
    files['environment'] = ''.join(f'{key}={value}\0' for key,value in env.items()).encode()
    return {key:base64.b64encode(value).decode() for key,value in files.items()}


def wait_for_result(ns,gw,limit,phase):
    start = renewed = time.monotonic()
    while time.monotonic()-start < limit:
        if time.monotonic()-renewed > 65:
            refresh(ns,gw,False)
            renewed = time.monotonic()
        pods = json.loads(cluster.k('-n',ns,'get','pods','-l','job-name=launch','-o','json'))['items']
        if len(pods)>1:
            raise ValueError
        if pods:
            status = pods[0]['status']
            for cs in status.get('initContainerStatuses',[]) + status.get('containerStatuses',[]):
                state = cs['state']
                if state.get('waiting',{}).get('reason') in ('ErrImagePull','ImagePullBackOff','CreateContainerConfigError'):
                    phase('image')
                    raise ValueError
                if 'terminated' in state:
                    if state['terminated']['exitCode']:
                        phase('cli' if cs['name']=='cli' else 'client')
                        raise ValueError
                    if cs['name']=='launch':
                        return json.loads(state['terminated']['message'])
        time.sleep(5)
    phase('timeout')
    raise ValueError


def launch(work,op):
    prefix = os.environ['OCE_TEST_PREFIX']
    if not re.fullmatch('fs[0-9]+',prefix) or op not in ('install','repair'):
        raise ValueError
    gw = (Path(os.environ['OCE_TEST_GW_DIR'])/'name').read_text().strip()
    ns = prefix+'-cli-'+op+'-'+os.environ['OCE_ATTEMPT']
    limit = 3120 if op=='install' else 370
    def phase(value):
        (work/'cli-phase').write_text(value)
    phase('inputs')
    task = inputs(work,op,gw)
    cluster.check_cluster()
    phase('namespace')
    record = json.loads(cluster.k('create','namespace',ns,'-o','json'))['metadata']
    if record['name']!=ns or not record['uid']:
        raise ValueError
    handle = work/'cli-owner.json'
    handle.write_text(json.dumps(dict(name=ns,uid=record['uid'])))
    try:
        phase('policy')
        ips = [ipaddress.IPv4Address(ip) for ip in Path(os.environ['OCE_CLI_IP_FILE']).read_text().splitlines()]
        if not 1 <= len(ips) <= 16 or not all(ip.is_global for ip in ips):
            raise ValueError
        cluster.create(dict(apiVersion='networking.k8s.io/v1',kind='NetworkPolicy',
            metadata=dict(namespace=ns,name='gateway-only'),spec=dict(podSelector={},policyTypes=['Ingress','Egress'],
            ingress=[],egress=[dict(to=[{'ipBlock':{'cidr':str(ip)+'/32'}} for ip in ips],ports=[dict(protocol='TCP',port=443)]),
                dict(to=[{'namespaceSelector':{'matchLabels':{'kubernetes.io/metadata.name':'openshift-dns'}}}],
                     ports=[dict(protocol=p,port=n) for p in ['UDP','TCP'] for n in [53,5353]])])))
        phase('login')
        refresh(ns,gw,True)
        phase('job')
        cluster.create(dict(apiVersion='v1',kind='Secret',metadata=dict(namespace=ns,name='task'),data=task))
        cluster.create(manifest(ns,op,limit))
        phase('waiting')
        result = wait_for_result(ns,gw,limit,phase)
    finally:
        remove(handle,prefix)
    phase('result')
    if op=='install':
        (work/'install-phase').write_text(result['phase'])
        if result.get('installer'):
            (work/'agent-result.json').write_text(json.dumps(result['installer']))
        if not result.get('clean'):
            (work/'gateway-provider-cleanup-failed').touch()
            return False
    else:
        (work/'native-phase').write_text(result['phase'])
        if result.get('ok'):
            (work/'decision').write_text(json.dumps(result['decision']))
    return result.get('ok') is True


def remove(handle,prefix):
    record = json.loads(handle.read_text())
    ns, uid = record['name'],record['uid']
    if not re.fullmatch(re.escape(prefix)+'-cli-(install|repair)-[123]',ns) or not uid:
        raise ValueError
    if cluster.namespace(ns) is not None:
        opts = dict(apiVersion='v1',kind='DeleteOptions',preconditions=dict(uid=uid))
        cluster.k('delete','--raw','/api/v1/namespaces/'+ns,'-f','-',data=json.dumps(opts).encode())
        for _ in range(40):
            if cluster.namespace(ns) is None:
                break
            time.sleep(2)
        else:
            raise ValueError
    handle.unlink()


if __name__ == '__main__':
    work = Path(os.environ['WORK_DIR'])
    if sys.argv[1]=='cleanup':
        remove(work/'cli-owner.json',os.environ['OCE_TEST_PREFIX'])
    else:
        sys.exit(0 if launch(work,sys.argv[1]) else 1)
