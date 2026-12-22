#!/usr/bin/env python3
import http.client
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_inference_proxy as proxy


class RelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = mock.Mock(return_value=(200, 'application/json', b'{"ok":true}'))
        cls.relay = proxy.Relay('x' * 64, 'long-lived-key', time.time() + 600, cls.backend)
        cls.server = proxy.LimitedServer(('127.0.0.1', 0), proxy.handler(cls.relay))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.backend.reset_mock(return_value=True, side_effect=True)
        self.backend.return_value = (200, 'application/json', b'{"ok":true}')
        self.relay.calls = 0

    def request(self, path, token='x' * 64, body=b'{"model":"test"}'):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            connection.request('POST', path, body=body, headers={'Authorization': 'Bearer ' + token,
                                                                 'Content-Type': 'application/json'})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_scoped_request_forwards_only_to_fixed_backend(self):
        status, body = self.request('/v1/responses')
        self.assertEqual(status, 200)
        self.assertEqual(body, b'{"ok":true}')
        self.backend.assert_called_once_with('/v1/responses', b'{"model":"test"}', 'long-lived-key')

    def test_wrong_token_or_unapproved_path_never_reaches_backend(self):
        self.assertEqual(self.request('/v1/responses', token='wrong')[0], 401)
        self.assertEqual(self.request('/v1/responses?url=https://evil.invalid')[0], 404)
        self.assertEqual(self.request('/v1/other')[0], 404)
        self.backend.assert_not_called()

    def test_invalid_json_and_exhausted_budget_are_rejected(self):
        self.assertEqual(self.request('/v1/responses', body=b'not-json')[0], 400)
        self.relay.calls = proxy.MAX_CALLS
        self.assertEqual(self.request('/v1/responses')[0], 429)
        self.backend.assert_not_called()

    def test_upstream_key_never_leaves_in_response(self):
        self.backend.return_value = (200, 'application/json', b'{"leak":"long-lived-key"}')
        status, body = self.request('/v1/responses')
        self.assertEqual(status, 502)
        self.assertNotIn(b'long-lived-key', body)

    def test_upstream_redirects_are_not_followed(self):
        response = mock.Mock(status=302)
        connection = mock.Mock()
        connection.getresponse.return_value = response
        with mock.patch.object(proxy.http.client, 'HTTPSConnection', return_value=connection), \
             mock.patch.object(proxy.ssl, 'create_default_context', return_value=mock.Mock()):
            with self.assertRaises(proxy.RelayError):
                proxy.request_upstream('/v1/responses', b'{}', 'upstream-key')
        connection.request.assert_called_once()
        connection.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
