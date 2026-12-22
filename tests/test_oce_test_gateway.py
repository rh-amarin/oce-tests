#!/usr/bin/env python3
import hashlib
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator as c
import oce_test_gateway as g
from test_oce_worker import Store


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        c.transact(self.store, c.claim, 'run', 'worker')
        self.name = 'oce-runtime-' + hashlib.sha256(b'run').hexdigest()[:16]
        self.record = {'id': 'TestGateway12345', 'name': self.name, 'phase': 'Running', 'status': 'Healthy',
                       'gateway_version': '0.1.12-rhaiv.2', 'generation': 2, 'observed_generation': 2,
                       'namespace': 'openshell-0123456789abcdef', 'cluster_id': 'Cluster12345678',
                       'route_address': 'grpcs://gateway.example.test:443',
                       'oidc': {'issuer': 'https://login.example.test/realms/hypershell'}}
        self.client = mock.Mock()
        self.client.create_once.return_value = 'TestGateway12345'
        self.client.get.return_value = self.record
        self.absence = mock.Mock(return_value=True)
        self.gateway = g.WorkerGateway(self.client, self.absence)

    def test_created_gateway_is_recorded_and_only_deleted_after_intent(self):
        result = self.gateway.begin(self.store, 'run', 'worker', 1)
        self.assertEqual(result['version'], '0.1.12-rhaiv.2')
        self.assertEqual(result['build'], 'rhaiv.2')
        self.assertEqual(self.store.state['runs']['run']['test_gateway']['state'], 'ready')
        self.assertTrue(self.gateway.end(self.store, 'run', 'worker', 1))
        self.client.delete_once.assert_called_once_with('TestGateway12345')
        self.assertEqual(self.store.state['runs']['run']['test_gateway']['state'], 'removed')

    def test_unknown_create_is_not_retried_and_keeps_lock(self):
        self.client.create_once.side_effect = TimeoutError()
        with self.assertRaises(g.GatewayError): self.gateway.begin(self.store, 'run', 'worker', 1)
        self.client.create_once.assert_called_once()
        self.assertEqual(self.store.state['runs']['run']['test_gateway']['state'], 'creating')
        self.assertIsNotNone(self.store.state['owner'])

    def test_unconfirmed_deletion_is_not_repeated(self):
        self.gateway.begin(self.store, 'run', 'worker', 1)
        self.absence.return_value = False
        for _ in range(2):
            with self.assertRaises(g.GatewayError): self.gateway.end(self.store, 'run', 'worker', 1)
        self.client.delete_once.assert_called_once()
        self.assertEqual(self.store.state['runs']['run']['test_gateway']['state'], 'deleting')

    def test_unknown_delete_is_not_assumed_successful(self):
        self.gateway.begin(self.store, 'run', 'worker', 1)
        self.client.delete_once.side_effect = TimeoutError()
        with self.assertRaises(g.GatewayError): self.gateway.end(self.store, 'run', 'worker', 1)
        self.absence.assert_not_called()
        self.assertNotIn('delete_accepted', self.store.state['runs']['run']['test_gateway'])

    def test_stale_worker_cannot_delete_gateway(self):
        self.gateway.begin(self.store, 'run', 'worker', 1)
        with self.assertRaises(g.GatewayError): self.gateway.end(self.store, 'run', 'stale', 1)
        self.client.delete_once.assert_not_called()

    def test_gateway_must_be_current_healthy_and_https(self):
        for change in ({'status': 'Degraded'}, {'observed_generation': 1},
                       {'route_address': 'grpc://gateway.example.test:80'}):
            with self.subTest(change=change), self.assertRaises(g.GatewayError):
                g.observe({**self.record, **change}, 'TestGateway12345', self.name)


if __name__ == '__main__':
    unittest.main()
