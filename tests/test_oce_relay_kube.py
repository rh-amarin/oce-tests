#!/usr/bin/env python3
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator as c
import oce_relay_kube as relay
from test_oce_worker import Store
from test_oce_manifest import sample


class FakeClient:
    def __init__(self):
        self.uid = None
        self.calls = []
    def get_namespace(self, namespace):
        self.calls.append('get')
        return self.uid
    def create_namespace(self, namespace):
        self.calls.append('namespace')
        self.uid = 'NamespaceUID12345'
        return self.uid
    def create_objects(self, objects):
        self.calls.append(objects['kind'])
    def create_secret(self, namespace, token, upstream):
        self.calls.append('secret')
    def wait_ready(self, namespace, host):
        self.calls.append('ready')
        return True
    def delete_namespace(self, namespace, uid):
        self.calls.append('delete')
        if self.uid != uid: return False
        self.uid = None
        return True


class WorkerRelayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.key = self.root / 'upstream'
        self.key.write_text('private-upstream-key')
        self.store = Store()
        self.tx(c.claim, 'run', 'worker')
        manifest = sample()
        manifest['openshell_gateway_id'] = 'TestGateway12345'
        self.tx(c.pin_manifest, 'run', 'worker', 1, manifest)
        self.tx(c.reserve_attempt, 'run', 'worker', 1, 'exec', 'sha')
        self.tx(c.reserve_credential, 'run', 'worker', 1, 'exec', 'TestGateway12345', 'oce-attempt-one')
        self.tx(c.record_credential, 'run', 'worker', 1, 'exec', 'Account12345678', '12345678-1234-1234-1234-123456789abc')
        self.client = FakeClient()
        source = 'print("trusted")\n'
        self.worker = relay.WorkerRelay(str(self.root), source, hashlib.sha256(source.encode()).hexdigest(),
                                       'apps.example.test', '172.30.0.10', ['1.1.1.1'], str(self.key), self.client)

    def tx(self, operation, *args):
        return c.transact(self.store, operation, *args)[1]

    def begin(self):
        return self.worker.begin(self.store, 'run', 'worker', 1, 'exec')

    def test_secret_stays_out_of_journal_and_namespace_cleanup_is_uid_bound(self):
        self.assertTrue(self.begin())
        record = self.store.state['runs']['run']['attempts'][-1]['relay']
        self.assertEqual(record['state'], 'active')
        self.assertEqual(self.client.calls[:4], ['get', 'namespace', 'NetworkPolicy', 'secret'])
        connection = self.worker.connection('exec')
        self.assertTrue(Path(connection['token_file']).is_file())
        self.assertNotIn('private-upstream-key', json.dumps(self.store.state))
        self.assertTrue(self.worker.end(self.store, 'run', 'worker', 1, 'exec'))
        self.assertFalse(Path(connection['token_file']).exists())
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['relay']['state'], 'removed')

    def test_namespace_replacement_is_never_deleted(self):
        self.begin()
        self.client.uid = 'AnotherNamespaceUID'
        with self.assertRaises(relay.RelayUncertain):
            self.worker.end(self.store, 'run', 'worker', 1, 'exec')
        self.assertNotIn('delete', self.client.calls)
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['relay']['state'], 'active')

    def test_unknown_namespace_creation_retains_lock(self):
        self.client.create_namespace = mock.Mock(side_effect=TimeoutError())
        with self.assertRaises(relay.RelayUncertain): self.begin()
        with self.assertRaises(relay.RelayUncertain):
            self.worker.end(self.store, 'run', 'worker', 1, 'exec')
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['relay']['state'], 'creating')
        self.assertIsNotNone(self.store.state['owner'])

    def test_stale_worker_cannot_delete_namespace(self):
        self.begin()
        with self.assertRaises(relay.RelayUncertain):
            self.worker.end(self.store, 'run', 'stale', 1, 'exec')
        self.assertNotIn('delete', self.client.calls)
        self.assertTrue(Path(self.worker.connection('exec')['token_file']).is_file())


class KubectlClientTests(unittest.TestCase):
    @mock.patch('oce_relay_kube.subprocess.run')
    def test_requires_exact_tls_verified_cluster(self, run):
        def output(server, insecure=False):
            data = {'clusters': [{'cluster': {'server': server, 'insecure-skip-tls-verify': insecure}}]}
            return mock.Mock(returncode=0, stdout=json.dumps(data).encode())
        run.return_value = output(relay.CLUSTER_API)
        relay.KubectlClient('/private/tmp/kubeconfig')
        for server, insecure in [('https://other.invalid', False), (relay.CLUSTER_API, True)]:
            run.return_value = output(server, insecure)
            with self.assertRaises(relay.RelayError):
                relay.KubectlClient('/private/tmp/kubeconfig')


if __name__ == '__main__':
    unittest.main()
