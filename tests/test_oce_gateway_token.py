#!/usr/bin/env python3
import copy
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_gateway_token as gateway_token


class GatewayTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'bundle'
        self.gateway, self.endpoint = 'TestGateway12345', 'https://gateway.example.test'
        self.token_endpoint = 'https://auth.example.test/token'
        self.bundle = {'id': 'account', 'gateway_id': self.gateway, 'subject': 'subject', 'status': 'ready',
            'role': 'openshell-admin', 'expires_at': (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat(),
            'credential': {'grant_type': 'client_credentials', 'gateway_endpoint': self.endpoint,
                'token_endpoint': self.token_endpoint, 'client_id': 'client', 'client_secret': 'private',
                'audience': 'audience', 'scope': 'scope'}}
        self.save()
        self.state = {'owner': {'run_id': 'run', 'worker_id': 'worker', 'generation': 1}, 'gateway': {'id': 'SharedGateway'},
            'runs': {'run': {'state': 'testing', 'test_gateway': {'state': 'ready', 'id': self.gateway}, 'attempts': [{
                'execution_id': 'run-attempt-1', 'credential': {'state': 'active', 'gateway_id': self.gateway,
                                                                  'account_id': 'account', 'subject': 'subject'}}]}}}
        self.store = mock.Mock()
        self.store.read.side_effect = lambda: (1, copy.deepcopy(self.state))
        self.credentials = mock.Mock()
        self.credentials.path_for.return_value = str(self.path)
        self.post = mock.Mock(return_value=b'{"access_token":"token-value","token_type":"Bearer"}')
        self.supplier = gateway_token.GatewayTokenSupplier(self.store, 'run', 'worker', 1, 'run-attempt-1',
                      self.credentials, self.gateway, self.token_endpoint, self.endpoint, self.post)

    def save(self):
        self.path.write_text(json.dumps(self.bundle))
        self.path.chmod(0o600)

    def test_token_uses_only_recorded_identity(self):
        self.assertEqual(self.supplier(), 'token-value')
        url, data = self.post.call_args.args
        self.assertEqual(url, self.token_endpoint)
        self.assertEqual(parse_qs(data.decode())['client_id'], ['client'])

    def test_rejects_mismatched_identity_permissions_and_shared_gateway(self):
        for change in ('subject', 'permissions', 'shared', 'endpoint'):
            with self.subTest(change=change):
                before = copy.deepcopy(self.state)
                original = copy.deepcopy(self.bundle)
                if change == 'subject': self.bundle['subject'] = 'other'; self.save()
                if change == 'permissions': self.path.chmod(0o644)
                if change == 'shared': self.state['gateway']['id'] = self.gateway
                if change == 'endpoint': self.bundle['credential']['token_endpoint'] = 'https://evil.example.test'; self.save()
                with self.assertRaises(gateway_token.TokenError): self.supplier()
                self.state, self.bundle = before, original
                self.save()
        self.post.assert_not_called()

    def test_empty_optional_scope_is_omitted(self):
        self.bundle['credential']['scope'] = ''
        self.save()
        self.assertEqual(self.supplier(), 'token-value')
        self.assertNotIn('scope', parse_qs(self.post.call_args.args[1].decode()))

    def test_interruption_during_exchange_does_not_return_a_token(self):
        def interrupt(*args):
            self.state['runs']['run']['interrupt'] = 'revoked'
            return b'{"access_token":"token-value","token_type":"Bearer"}'
        self.post.side_effect = interrupt
        with self.assertRaises(gateway_token.TokenError): self.supplier()

    def test_transport_error_never_exposes_secrets(self):
        self.post.side_effect = ValueError('private token-value')
        with self.assertRaises(gateway_token.TokenError) as raised:
            self.supplier()
        self.assertNotIn('private', str(raised.exception))
        self.assertNotIn('token-value', str(raised.exception))

    def test_redirect_is_refused(self):
        self.assertIsNone(gateway_token.NoRedirect().redirect_request(None, None, 302, 'redirect', None, 'https://elsewhere.test'))


if __name__ == '__main__':
    unittest.main()
