#!/usr/bin/env python3
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_model_config as m


class ModelConfigTests(unittest.TestCase):
    def test_default_and_exact_relay_host(self):
        self.assertEqual(m.host('', ''), m.DEFAULT)
        host = 'oce-relay-0123456789abcdef.apps.example.test'
        self.assertEqual(m.host(host, 'apps.example.test'), host)

    def test_rejects_untrusted_or_malformed_destinations(self):
        for host, domain in [('evil.invalid', 'apps.example.test'),
                             ('oce-relay-0123456789abcdef.apps.example.test.evil', 'apps.example.test'),
                             ('oce-relay-0123456789abcdef.apps..example.test', 'apps..example.test'),
                             ('oce-relay-0123456789abcdeg.apps.example.test', 'apps.example.test')]:
            with self.assertRaises(ValueError): m.host(host, domain)


if __name__ == '__main__':
    unittest.main()
