#!/usr/bin/env python3
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator as c
import oce_ephemeral_identity as identity
from test_oce_worker import Store
from test_oce_manifest import sample


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name).resolve() / 'gateway.json')
        self.now = datetime.datetime(2026, 12, 22, tzinfo=datetime.timezone.utc)
        self.store = Store()
        self.tx(c.claim, 'run', 'worker')
        manifest = sample()
        manifest['openshell_gateway_id'] = 'TestGateway12345'
        self.tx(c.pin_manifest, 'run', 'worker', 1, manifest)
        self.tx(c.record_gateway, 'run', 'worker', 1, 'SharedGateway123')
        name = 'oce-runtime-' + hashlib.sha256(b'run').hexdigest()[:16]
        self.tx(c.reserve_test_gateway, 'run', 'worker', 1, name)
        self.tx(c.record_test_gateway, 'run', 'worker', 1, 'TestGateway12345')
        self.tx(c.ready_test_gateway, 'run', 'worker', 1, 'TestGateway12345',
                manifest['openshell_version'], manifest['openshell_build'],
                'openshell-0123456789abcdef', 'Cluster12345678')
        self.tx(c.reserve_attempt, 'run', 'worker', 1, 'exec', 'sha')
        self.client = mock.Mock()
        self.client.create_once.side_effect = self.write_credential
        self.client.list_accounts.return_value = []

    def tx(self, operation, *args):
        return c.transact(self.store, operation, *args)[1]

    def write_credential(self, gateway, name, path):
        data = {'id': 'Account12345678', 'subject': '12345678-1234-1234-1234-123456789abc', 'gateway_id': gateway, 'name': name,
                'role': 'openshell-admin', 'status': 'ready', 'expires_at': '2026-12-22T02:00:00Z',
                'credential': {'client_secret': 'private-secret', 'client_id': 'client', 'audience': 'aud',
                               'gateway_endpoint': 'https://gateway.test', 'token_endpoint': 'https://login.test/token',
                               'grant_type': 'client_credentials'}}
        Path(path).write_text(json.dumps(data))
        os.chmod(path, 0o600)

    def create(self):
        return identity.create(self.store, 'run', 'worker', 1, 'exec', 'TestGateway12345', self.path,
                               'https://gateway.test', 'https://login.test/token', self.client, now=self.now)

    @mock.patch('oce_ephemeral_identity.subprocess.run')
    def test_hsctl_requests_two_hour_admin_only_for_the_given_gateway(self, run):
        run.return_value.returncode = 0
        identity.HsctlClient().create_once('TestGateway12345', 'oce-attempt-test', self.path)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index('--gateway-id') + 1], 'TestGateway12345')
        self.assertEqual(command[command.index('--role') + 1], 'openshell-admin')
        self.assertEqual(command[command.index('--expires-in') + 1], '2h')

    def test_scoped_expiring_credential_is_reserved_and_revoked(self):
        result = self.create()
        self.assertEqual(result['account_id'], 'Account12345678')
        self.assertNotIn('private-secret', json.dumps(self.store.state))
        self.assertTrue(identity.revoke(self.store, 'run', 'worker', 1, 'exec', self.client))
        record = self.store.state['runs']['run']['attempts'][-1]['credential']
        self.assertEqual(record['state'], 'revoked')
        self.assertEqual(record['subject'], '12345678-1234-1234-1234-123456789abc')
        self.client.delete.assert_called_once_with('TestGateway12345', 'Account12345678')

    def test_unknown_create_is_not_retried_and_keeps_reservation(self):
        self.client.create_once.side_effect = TimeoutError()
        with self.assertRaises(identity.CredentialUncertain): self.create()
        self.client.create_once.assert_called_once()
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['credential']['state'], 'creating')
        self.assertIsNotNone(self.store.state['owner'])

    def test_unknown_revoke_keeps_lock_when_account_remains(self):
        self.create()
        self.client.delete.side_effect = TimeoutError()
        self.client.list_accounts.return_value = [{'id': 'Account12345678'}]
        with self.assertRaises(identity.CredentialUncertain):
            identity.revoke(self.store, 'run', 'worker', 1, 'exec', self.client)
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['credential']['state'], 'active')

    def test_stale_worker_cannot_revoke(self):
        self.create()
        with self.assertRaises(identity.CredentialUncertain):
            identity.revoke(self.store, 'run', 'old-worker', 1, 'exec', self.client)
        self.client.delete.assert_not_called()

    def test_expired_or_broad_credential_is_rejected_and_secret_file_removed(self):
        def unsafe(gateway, name, path):
            self.write_credential(gateway, name, path)
            data = json.loads(Path(path).read_text())
            data['role'] = 'openshell-user'
            Path(path).write_text(json.dumps(data))
        self.client.create_once.side_effect = unsafe
        with self.assertRaises(identity.CredentialUncertain): self.create()
        self.assertFalse(Path(self.path).exists())
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['credential']['state'], 'creating')

    def test_missing_subject_is_inconclusive_and_secret_is_removed(self):
        def unsafe(gateway, name, path):
            self.write_credential(gateway, name, path)
            data = json.loads(Path(path).read_text())
            del data['subject']
            Path(path).write_text(json.dumps(data))
        self.client.create_once.side_effect = unsafe
        with self.assertRaises(identity.CredentialUncertain):
            self.create()
        self.assertFalse(Path(self.path).exists())
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['credential']['state'], 'creating')

    def test_secret_file_must_not_be_world_readable(self):
        def unsafe(gateway, name, path):
            self.write_credential(gateway, name, path)
            os.chmod(path, 0o644)
        self.client.create_once.side_effect = unsafe
        with self.assertRaises(identity.CredentialUncertain): self.create()
        self.assertFalse(Path(self.path).exists())

    def test_admin_credential_is_never_created_on_shared_gateway(self):
        with self.assertRaises(identity.CredentialError):
            identity.create(self.store, 'run', 'worker', 1, 'exec', 'SharedGateway123', self.path,
                            'https://gateway.test', 'https://login.test/token', self.client, now=self.now)
        self.client.create_once.assert_not_called()

    def test_nonprivate_directory_or_endpoint_is_rejected_before_reserving(self):
        with self.assertRaises(identity.CredentialError):
            identity.create(self.store, 'run', 'worker', 1, 'exec', 'TestGateway12345', self.path,
                            'http://gateway.test', 'https://login.test/token', self.client, now=self.now)
        self.assertNotIn('credential', self.store.state['runs']['run']['attempts'][-1])


if __name__ == '__main__':
    unittest.main()
