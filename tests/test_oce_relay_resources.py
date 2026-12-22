#!/usr/bin/env python3
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_relay_resources as r


class ResourcesTests(unittest.TestCase):
    def setUp(self):
        self.source = 'print("trusted")\n'
        self.args = {'execution_id': 'issue-7-grant-8-attempt-1', 'domain': 'apps.example.test',
                     'dns_ip': '172.30.0.10', 'upstream_ips': ['1.1.1.1'], 'source': self.source,
                     'source_sha256': hashlib.sha256(self.source.encode()).hexdigest(),
                     'deadline': 1600, 'now': 1000}

    def test_isolated_objects_have_no_secret_data_and_fixed_network(self):
        result = r.build(**self.args)
        self.assertTrue(result['namespace'].startswith('oce-relay-'))
        resources = result['objects']['items']
        self.assertEqual({x['kind'] for x in resources}, {'ConfigMap', 'Deployment', 'Service', 'Route', 'NetworkPolicy'})
        serialized = json.dumps(resources)
        self.assertNotIn('client_secret', serialized)
        self.assertIn('1.1.1.1/32', serialized)
        self.assertNotIn('0.0.0.0/0', serialized)
        deployment = next(x for x in resources if x['kind'] == 'Deployment')
        self.assertFalse(deployment['spec']['template']['spec']['automountServiceAccountToken'])

    def test_source_domain_and_egress_are_checked(self):
        for change in ({'source_sha256': '0' * 64}, {'domain': 'bad..host'},
                       {'upstream_ips': ['0.0.0.0']}, {'dns_ip': 'bad'}, {'deadline': 20000}):
            with self.subTest(change=change), self.assertRaises(r.RelayResourcesError):
                r.build(**{**self.args, **change})


if __name__ == '__main__':
    unittest.main()
