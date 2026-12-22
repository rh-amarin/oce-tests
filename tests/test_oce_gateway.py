#!/usr/bin/env python3
import pathlib
import sys
import unittest
import json
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_gateway as g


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
