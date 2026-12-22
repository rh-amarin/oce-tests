#!/usr/bin/env python3
"""Short-lived token supplier for the recorded disposable gateway identity.

The credential file and its endpoints must be provisioned by trusted runner
code. Neither credentials, tokens nor HTTP error bodies are logged.
"""
import datetime
import json
import os
import stat
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

import oce_ephemeral_identity


class TokenError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _post(url, data):
    request = Request(url, data=data, method='POST', headers={'Content-Type': 'application/x-www-form-urlencoded',
                                                              'Accept': 'application/json'})
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        if response.status != 200:
            raise TokenError('gateway token unavailable')
        return response.read(100_001)


class GatewayTokenSupplier:
    def __init__(self, store, run_id, worker_id, generation, execution_id, credentials, gateway_id,
                 token_endpoint, gateway_endpoint, post=_post):
        self.store, self.run_id, self.worker_id, self.generation = store, run_id, worker_id, generation
        self.execution_id, self.credentials, self.gateway_id = execution_id, credentials, gateway_id
        self.token_endpoint = oce_ephemeral_identity._url(token_endpoint)
        self.gateway_endpoint = oce_ephemeral_identity._url(gateway_endpoint)
        self.post = post

    def __call__(self):
        try:
            _, state = self.store.read()
            run = state['runs'][self.run_id]
            attempt = run['attempts'][-1]
            recorded = attempt['credential']
            if (state['owner'] != {'run_id': self.run_id, 'worker_id': self.worker_id, 'generation': self.generation} or
                    run['state'] != 'testing' or run.get('interrupt') is not None or
                    attempt['execution_id'] != self.execution_id or recorded['state'] != 'active' or
                    recorded['gateway_id'] != self.gateway_id or run['test_gateway']['state'] != 'ready' or
                    run['test_gateway']['id'] != self.gateway_id or (state.get('gateway') or {}).get('id') == self.gateway_id):
                raise ValueError
            path = self.credentials.path_for(self.execution_id)
            fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                        stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 100_000):
                    raise ValueError
                bundle = json.load(stream)
            cred = bundle['credential']
            expiry = datetime.datetime.fromisoformat(bundle['expires_at'].replace('Z', '+00:00'))
            if (bundle['id'] != recorded['account_id'] or bundle['gateway_id'] != self.gateway_id or
                    bundle['subject'] != recorded['subject'] or bundle['status'] != 'ready' or
                    bundle['role'] != 'openshell-admin' or cred['grant_type'] != 'client_credentials' or
                    cred['gateway_endpoint'] != self.gateway_endpoint or cred['token_endpoint'] != self.token_endpoint or
                    expiry.tzinfo is None or expiry <= datetime.datetime.now(datetime.timezone.utc)):
                raise ValueError
            form = {'grant_type': 'client_credentials'}
            for field in ('client_id', 'client_secret', 'audience', 'scope'):
                value = cred.get(field)
                if field in ('client_id', 'client_secret', 'audience') and not value:
                    raise ValueError
                if field == 'scope' and value == '':
                    continue
                if value is not None:
                    if not isinstance(value, str) or not value or len(value) > 8192 or any(c in value for c in '\r\n\x00'):
                        raise ValueError
                    form[field] = value
            raw = self.post(self.token_endpoint, urlencode(form).encode('ascii'))
            if not isinstance(raw, bytes) or len(raw) > 100_000:
                raise ValueError
            result = json.loads(raw)
            token = result['access_token']
            if (not isinstance(token, str) or not token or len(token) > 16_000 or
                    any(c in token for c in '\r\n\x00') or result.get('token_type', '').lower() != 'bearer'):
                raise ValueError
            # Recheck the lease after the network round trip; never return a token
            # after an interruption or ownership change observed by the runner.
            _, current = self.store.read()
            latest = current['runs'][self.run_id]
            if (current['owner'] != state['owner'] or latest.get('interrupt') is not None or
                    latest['state'] != 'testing' or latest['test_gateway'] != run['test_gateway'] or
                    latest['attempts'][-1] != attempt):
                raise ValueError
            return token
        except Exception:
            raise TokenError('gateway token unavailable') from None
