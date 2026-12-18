#!/usr/bin/env python3
"""Log the OpenShell CLI in to a gateway with its service-account bundle (SA_FILE).

Standalone copy of `hosted_dispatch.py gateway-login` from
openshift-online/hypershell (.hypershell/execute-sdlc). It mints an access
token with the client-credentials grant and writes the OpenShell CLI config
under ~/.config/openshell/gateways/NAME. The token is never printed.

Usage: gateway_login.py --bundle FILE --gateway NAME
"""
import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def write_secret(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(text)


def login(bundle_path, gateway):
    cred = (json.loads(Path(bundle_path).read_text()) or {}).get('credential') or {}
    for key in ('gateway_endpoint', 'issuer', 'token_endpoint', 'client_id', 'client_secret'):
        if not cred.get(key):
            raise SystemExit(f'gateway service-account bundle lacks {key}')
    form = dict(grant_type='client_credentials', client_id=cred['client_id'], client_secret=cred['client_secret'])
    if cred.get('audience'):
        form['audience'] = cred['audience']
    if cred.get('scope'):  # PlatformServiceAccount: the gateway scope hs-gw-<client>
        form['scope'] = cred['scope']
    request = Request(cred['token_endpoint'], data=urlencode(form).encode(), method='POST',
                      headers={'Content-Type': 'application/x-www-form-urlencoded'})
    try:
        with urlopen(request, timeout=30) as response:
            access = json.loads(response.read()).get('access_token')
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read() or b'{}')
        except ValueError:
            detail = {}
        reason = ': '.join(str(detail[k]) for k in ('error', 'error_description') if detail.get(k))
        raise SystemExit(f'gateway token request failed: HTTP {exc.code}' + (f' ({reason})' if reason else ''))
    except (OSError, ValueError) as exc:
        raise SystemExit(f'gateway token request failed: {exc.__class__.__name__}')
    if not access:
        raise SystemExit('gateway token response had no access_token')
    if cred.get('scope') and cred.get('audience'):
        # Keycloak issues a token even when the gateway scope is not linked yet;
        # such a token lacks the gateway audience and the gateway rejects it.
        import base64
        try:
            part = access.split('.')[1]
            claims = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
        except (IndexError, ValueError):
            raise SystemExit('gateway token is not a JWT') from None
        aud = claims.get('aud')
        if cred['audience'] not in (aud if isinstance(aud, list) else [aud]):
            raise SystemExit('gateway token lacks the gateway audience (scope not linked yet)')
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print(f'::add-mask::{access}', flush=True)
    directory = Path.home() / '.config/openshell/gateways' / gateway
    directory.mkdir(parents=True, exist_ok=True)
    metadata = dict(name=gateway, gateway_endpoint=cred['gateway_endpoint'], is_remote=True, gateway_port=0,
                    auth_mode='oidc', oidc_issuer=cred['issuer'], oidc_client_id=cred['client_id'],
                    oidc_audience=cred.get('audience') or cred['client_id'])
    (directory / 'metadata.json').write_text(json.dumps(metadata))
    write_secret(directory / 'oidc_token.json', json.dumps(dict(
        access_token=access, issuer=cred['issuer'], client_id=cred['client_id'])))
    (directory.parent.parent / 'active_gateway').write_text(gateway)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--bundle', required=True)
    parser.add_argument('--gateway', required=True)
    args = parser.parse_args()
    login(args.bundle, args.gateway)
    return 0


if __name__ == '__main__':
    sys.exit(main())
