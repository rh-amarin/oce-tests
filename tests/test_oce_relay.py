#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_relay as relay


class RelayLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.key = self.root / 'upstream'
        self.key.write_text('private-model-key')
        self.calls = []
        self.uid = 'NamespaceUID1234'
        self.state = None

    def kubectl(self, *args, data=None):
        self.calls.append(args)
        if args[:2] == ('config', 'view'):
            return json.dumps({'clusters': [{'cluster': {'server': relay.API}}]}).encode()
        if args[:2] == ('get', 'ingresses.config.openshift.io'):
            return b'apps.example.test'
        if args[:4] == ('-n', 'openshift-dns', 'get', 'service'):
            return b'172.30.0.10'
        if args[:2] == ('create', 'namespace'):
            self.name = args[2]
            self.state = self.uid
            return json.dumps({'metadata': {'name': self.name, 'uid': self.uid}}).encode()
        if args[:2] == ('get', 'namespace'):
            if self.state is None:
                return b''
            return json.dumps({'metadata': {'name': args[2], 'uid': self.state}}).encode()
        if args[:2] == ('delete', '--raw'):
            self.assertEqual(json.loads(data)['preconditions']['uid'], self.uid)
            self.state = None
        return b'{}'

    def test_scoped_relay_creates_and_deletes_owned_namespace(self):
        response = mock.MagicMock()
        response.__enter__.return_value.status = 200
        with mock.patch.object(relay, 'k', side_effect=self.kubectl), \
             mock.patch.object(relay.socket, 'getaddrinfo', return_value=[(None, None, None, None, ('8.8.8.8', 443))]), \
             mock.patch.object(relay.urllib.request, 'urlopen', return_value=response), \
             mock.patch('builtins.print') as output:
            relay.start(str(self.root), 'run-1', str(self.key))
            output.assert_called_once()
            self.assertTrue((self.root / 'relay.token').is_file())
            self.assertNotEqual((self.root / 'relay.token').read_text(), self.key.read_text())
            relay.stop(str(self.root))
        self.assertFalse((self.root / 'relay.json').exists())
        self.assertFalse((self.root / 'relay.token').exists())
        self.assertTrue(any(x[:2] == ('delete', '--raw') for x in self.calls))

    def test_trusted_job_has_no_direct_dns_dependency(self):
        ips = self.root / 'ips'
        ips.write_text('8.8.8.8\n')
        with mock.patch.dict(relay.os.environ, OCE_TRUSTED_JOB='yes', OCE_MODEL_IP_FILE=str(ips)), \
             mock.patch.object(relay, 'k', side_effect=self.kubectl), \
             mock.patch.object(relay.socket, 'getaddrinfo', side_effect=AssertionError), \
             mock.patch.object(relay.urllib.request, 'urlopen') as fetch, mock.patch('builtins.print'):
            fetch.return_value.__enter__.return_value.status = 200
            relay.start(str(self.root), 'run-2', str(self.key))
            relay.stop(str(self.root))
            ips.write_text('127.0.0.1\n')
            with self.assertRaises(relay.resources.RelayResourcesError):
                relay.start(str(self.root), 'run-3', str(self.key))
            self.assertIsNone(self.state)

    def test_replaced_namespace_is_never_deleted(self):
        name = 'oce-relay-0123456789abcdef'
        (self.root / 'relay.json').write_text(json.dumps({'namespace': name, 'uid': self.uid}))
        self.state = 'DifferentUID1234'
        with mock.patch.object(relay, 'k', side_effect=self.kubectl), self.assertRaises(ValueError):
            relay.stop(str(self.root))
        self.assertFalse(any(x[:2] == ('delete', '--raw') for x in self.calls))


if __name__ == '__main__':
    unittest.main()
