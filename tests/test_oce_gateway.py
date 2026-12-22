#!/usr/bin/env python3
import pathlib
import sys
import unittest
import json
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import oce_gateway as g
import oce_coordinator as c
from test_oce_worker import Store


def record():
    return {'name': 'oce-tests', 'id': 'gw-1', 'owner': 'account-1', 'placement': 'cluster-1', 'ready': True}


class GatewayTests(unittest.TestCase):
    def test_existing_gateway_is_verified_and_never_mutated(self):
        client = mock.Mock()
        client.list_by_name.return_value = [record()]
        self.assertEqual(g.ensure(client, 'account-1', 'cluster-1', 'gw-1'), {'id': 'gw-1', 'created': False})
        client.create_once.assert_not_called()

    def test_unknown_or_replaced_gateway_fails_closed(self):
        for change in ({'id': 'gw-2'}, {'owner': 'other'}, {'placement': 'other'}, {'ready': False}):
            client = mock.Mock()
            client.list_by_name.return_value = [dict(record(), **change)]
            with self.subTest(change=change), self.assertRaises(g.GatewayError):
                g.ensure(client, 'account-1', 'cluster-1', 'gw-1')
            client.create_once.assert_not_called()

    def test_atomic_creation_is_read_back_before_use(self):
        client = mock.Mock()
        client.list_by_name.side_effect = [[], [record()]]
        client.create_once.return_value = 'gw-1'
        self.assertEqual(g.ensure(client, 'account-1', 'cluster-1', creation_reserved=True, global_visibility_verified=True), {'id': 'gw-1', 'created': True})

    def test_filtered_visibility_cannot_authorize_creation(self):
        client = mock.Mock()
        client.list_by_name.return_value = []
        with self.assertRaises(g.GatewayError):
            g.ensure(client, 'account-1', 'cluster-1', creation_reserved=True)
        client.create_once.assert_not_called()

    def test_creation_requires_prior_durable_reservation(self):
        client = mock.Mock()
        client.list_by_name.return_value = []
        with self.assertRaises(g.GatewayError):
            g.ensure(client, 'account-1', 'cluster-1', global_visibility_verified=True)
        client.create_once.assert_not_called()

    def test_unknown_creation_outcome_does_not_retry_or_delete(self):
        client = mock.Mock()
        client.list_by_name.return_value = []
        client.create_once.side_effect = TimeoutError('secret')
        with self.assertRaises(g.GatewayError):
            g.ensure(client, 'account-1', 'cluster-1', creation_reserved=True, global_visibility_verified=True)
        client.create_once.assert_called_once()
        client.delete.assert_not_called()

    def test_known_gateway_disappearance_does_not_create_new(self):
        client = mock.Mock()
        client.list_by_name.return_value = []
        with self.assertRaises(g.GatewayError):
            g.ensure(client, 'account-1', 'cluster-1', 'gw-1')
        client.create_once.assert_not_called()


class WorkerGatewayTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        c.transact(self.store, c.claim, 'run', 'worker')
        self.client = mock.Mock()
        self.client.list_by_name.return_value = [record()]
        self.verify = mock.Mock(return_value=True)
        self.gateway = g.WorkerAgentGateway(self.client, 'account-1', 'cluster-1', self.verify)

    def test_existing_gateway_is_verified_recorded_and_reused(self):
        self.assertEqual(self.gateway.ensure(self.store, 'run', 'worker', 1), 'gw-1')
        self.assertEqual(self.store.state['gateway'], {'state': 'ready', 'id': 'gw-1'})
        self.assertEqual(self.gateway.ensure(self.store, 'run', 'worker', 1), 'gw-1')
        self.client.create_once.assert_not_called()
        self.assertEqual(self.verify.call_count, 2)

    def test_no_visibility_or_stale_owner_never_creates(self):
        self.client.list_by_name.return_value = []
        with self.assertRaises(g.GatewayError):
            self.gateway.ensure(self.store, 'run', 'worker', 1)
        with self.assertRaises(g.GatewayError):
            self.gateway.ensure(self.store, 'run', 'stale', 1)
        self.client.create_once.assert_not_called()
        self.assertIsNone(self.store.state['gateway'])

    def test_creation_is_reserved_and_unknown_outcome_is_not_retried(self):
        self.gateway = g.WorkerAgentGateway(self.client, 'account-1', 'cluster-1', self.verify,
                                            global_visibility_verified=True)
        self.client.list_by_name.side_effect = [[], []]
        self.client.create_once.side_effect = TimeoutError()
        with self.assertRaises(g.GatewayError):
            self.gateway.ensure(self.store, 'run', 'worker', 1)
        self.assertEqual(self.store.state['gateway']['state'], 'creating')
        with self.assertRaises(g.GatewayError):
            self.gateway.ensure(self.store, 'run', 'worker', 1)
        self.client.create_once.assert_called_once()

    def test_verified_creation_is_recorded_after_endpoint_check(self):
        self.gateway = g.WorkerAgentGateway(self.client, 'account-1', 'cluster-1', self.verify,
                                            global_visibility_verified=True)
        self.client.list_by_name.side_effect = [[], [], [record()]]
        self.client.create_once.return_value = 'gw-1'
        self.assertEqual(self.gateway.ensure(self.store, 'run', 'worker', 1), 'gw-1')
        self.assertEqual(self.store.state['gateway'], {'state': 'ready', 'id': 'gw-1'})
        self.verify.assert_called_once_with('gw-1')


class HsctlReadTests(unittest.TestCase):
    @mock.patch('subprocess.run')
    def test_normalizes_real_gateway_response(self, run):
        item = {'id': 'gw-1', 'name': 'oce-tests', 'created_by': 'amarin', 'cluster_id': 'cluster-1',
                'phase': 'Running', 'status': 'Healthy'}
        run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps({'kind': 'GatewayList', 'total': 1, 'items': [item]}).encode())
        self.assertEqual(g.HsctlReadClient().list_by_name('oce-tests'),
                         [{'id': 'gw-1', 'name': 'oce-tests', 'owner': 'amarin', 'placement': 'cluster-1', 'ready': True}])

    @mock.patch('subprocess.run')
    def test_rejects_incomplete_listing_or_identity(self, run):
        for data in ({'kind': 'GatewayList', 'total': 1, 'items': []},
                     {'kind': 'GatewayList', 'total': 1, 'items': [{'name': 'oce-tests'}]}):
            run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(data).encode())
            with self.assertRaises(g.GatewayError):
                g.HsctlReadClient().list_by_name('oce-tests')


if __name__ == '__main__':
    unittest.main()
