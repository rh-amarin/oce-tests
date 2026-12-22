#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import unittest
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_spoke_absence as a


class SpokeTests(unittest.TestCase):
    def setUp(self):
        self.server = 'https://spoke.example.test:6443'
        self.config = json.dumps({'clusters': [{'cluster': {'server': self.server}}]}).encode()
        self.gateway = {'state': 'deleting', 'delete_accepted': True, 'cluster_id': 'Cluster12345678',
                        'namespace': 'openshell-0123456789abcdef'}

    def client(self, names):
        rows = json.dumps({'items': [{'metadata': {'name': name}} for name in names]}).encode()
        return mock.patch.object(a.SpokeAbsence, '_run', side_effect=[self.config, rows])

    def test_requires_gateway_and_all_workspace_namespaces_to_be_absent(self):
        with self.client(['unrelated']):
            check = a.SpokeAbsence('/private/tmp/config', 'Cluster12345678', self.server)
            self.assertTrue(check(self.gateway))
        with self.client(['openshell-0123456789abcdef-default']):
            check = a.SpokeAbsence('/private/tmp/config', 'Cluster12345678', self.server)
            self.assertFalse(check(self.gateway))

    def test_wrong_cluster_or_unaccepted_deletion_fails(self):
        for change in ({'cluster_id': 'OtherCluster123'}, {'delete_accepted': False}):
            with self.client([]):
                check = a.SpokeAbsence('/private/tmp/config', 'Cluster12345678', self.server)
                with self.assertRaises(a.AbsenceError): check({**self.gateway, **change})

    def test_insecure_or_wrong_kubeconfig_is_rejected(self):
        config = json.dumps({'clusters': [{'cluster': {'server': self.server, 'insecure-skip-tls-verify': True}}]}).encode()
        with mock.patch.object(a.SpokeAbsence, '_run', return_value=config):
            with self.assertRaises(a.AbsenceError): a.SpokeAbsence('/private/tmp/config', 'Cluster12345678', self.server)


if __name__ == '__main__':
    unittest.main()
