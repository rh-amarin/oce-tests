#!/usr/bin/env python3
"""Log the OpenShell CLI in to a gateway with a CI token broker gateway token.

Standalone copy of `hosted_dispatch.py gateway-login` from
openshift-online/hypershell (.hypershell/execute-sdlc). It asks the broker
(ci-broker-exchange.sh) for a token whose audience is the gateway ID, acting as
the PlatformServiceAccount BROKER_SERVICE_ACCOUNT, and writes the OpenShell CLI
config under ~/.config/openshell/gateways/NAME. The token is never printed.
A broker token lives at most 180 seconds: run this again (or use --loop) to renew.

Usage: gateway_login.py --gateway NAME --gateway-file FILE [--loop SECONDS]
  FILE is the output of `hsctl get gateway ID` (JSON).
Exit: 0 logged in; 3 the broker refused (403); 4 gateway not ready yet; 1 other.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

EXCHANGE = Path(__file__).resolve().parent / 'ci-broker-exchange.sh'


class NotReady(Exception):
    pass


def write_atomic(path, text, mode):
    # Multiple gateway renewals share active_gateway. Each writer needs its
    # own temporary file so one cannot replace another writer's temporary file.
    fd, tmp = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        os.fchmod(fd, mode)
        handle = os.fdopen(fd, 'w')
        fd = -1
        with handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if fd != -1:
            os.close(fd)
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def connection(record):
    if not isinstance(record, dict) or not record.get('id'):
        raise NotReady('gateway record has no id')
    oidc = record.get('oidc') or {}
    if isinstance(oidc, str):
        try:
            oidc = json.loads(oidc)
        except ValueError:
            raise NotReady('gateway oidc is not valid JSON') from None
    endpoint = (record.get('route_address') or '').strip()
    if endpoint.startswith('grpcs://'):
        endpoint = 'https://' + endpoint[len('grpcs://'):]
    elif endpoint.startswith('grpc://'):
        endpoint = 'http://' + endpoint[len('grpc://'):]
    missing = [k for k in ('issuer', 'client_id', 'audience') if not (isinstance(oidc, dict) and oidc.get(k))]
    if not endpoint:
        missing.insert(0, 'route_address')
    if missing:
        raise NotReady(f'gateway not ready (phase {record.get("phase") or "-"}): no {", ".join(missing)}')
    return record['id'], endpoint, oidc


def broker_token(gateway_id, attempts, delay, timeout):
    with tempfile.TemporaryDirectory(prefix='gw-token-') as directory:
        out = Path(directory, 'token')
        env = dict(os.environ, BROKER_AUDIENCE=gateway_id,
                   FULLSEND_EXCHANGE_ATTEMPTS=str(attempts), FULLSEND_EXCHANGE_DELAY=str(delay))
        try:
            rc = subprocess.run(['bash', str(EXCHANGE), str(out)], env=env, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            raise SystemExit(f'gateway token request timed out after {timeout}s')
        if rc == 3:
            print('the CI token broker refused the gateway token (HTTP 403)', file=sys.stderr)
            sys.exit(3)
        if rc:
            raise SystemExit(f'gateway token request failed (exit {rc})')
        access = out.read_text().strip() if out.is_file() else ''
    if not access:
        raise SystemExit('the CI token broker returned no gateway token')
    return access


def login(gateway, record_path, attempts=5, delay=5, timeout=600):
    if os.getenv('OCE_TRUSTED_JOB') == 'yes':
        # The trusted sandbox already has the OCE account for the test gateway.
        # GitHub OIDC and CI Trust stay on the runner.
        subprocess.run([sys.executable, '-I', str(EXCHANGE.parent.parent / 'sa_login.py'),
                        '--bundle', os.environ['SA_FILE'], '--gateway', gateway],
                       check=True, timeout=timeout)
        return
    record = json.loads(Path(record_path).read_text())
    gateway_id, endpoint, oidc = connection(record)
    access = broker_token(gateway_id, attempts, delay, timeout)
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print(f'::add-mask::{access}', flush=True)
    directory = Path.home() / '.config/openshell/gateways' / gateway
    directory.mkdir(parents=True, exist_ok=True)
    metadata = dict(name=gateway, gateway_endpoint=endpoint, is_remote=True, gateway_port=0,
                    auth_mode='oidc', oidc_issuer=oidc['issuer'], oidc_client_id=oidc['client_id'],
                    oidc_audience=oidc['audience'])
    write_atomic(directory / 'metadata.json', json.dumps(metadata), 0o644)
    write_atomic(directory / 'oidc_token.json', json.dumps(dict(
        access_token=access, issuer=oidc['issuer'], client_id=oidc['client_id'])), 0o600)
    write_atomic(directory.parent.parent / 'active_gateway', gateway, 0o644)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--gateway', required=True)
    parser.add_argument('--gateway-file', required=True)
    parser.add_argument('--loop', type=int, default=0, help='renew every N seconds until killed')
    args = parser.parse_args()
    try:
        login(args.gateway, args.gateway_file)
    except NotReady as exc:
        print(exc, file=sys.stderr)
        return 4
    while args.loop:
        time.sleep(args.loop)
        try:
            # A renewal must finish while the current token is still valid.
            login(args.gateway, args.gateway_file, attempts=2, delay=2, timeout=45)
        except (SystemExit, NotReady, OSError, ValueError) as exc:
            print(f'gateway token renewal failed: {exc}; retrying in 15s', file=sys.stderr)
            time.sleep(15)
    return 0


if __name__ == '__main__':
    sys.exit(main())
