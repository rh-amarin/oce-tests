#!/usr/bin/env python3
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_grpc_exec as stream


class ExecStreamTests(unittest.TestCase):
    def test_only_a_complete_terminal_event_is_accepted(self):
        data = b'{"stdout":{"data":"aGVsbG8="}}\n{"exit":{"exitCode":7}}'
        self.assertEqual(stream.terminal_event(data, 0), stream.ExecExit(7))
        self.assertEqual(stream.terminal_event(b'{"exit":{}}', 0), stream.ExecExit(0))
        for raw, status in ((data, 1), (b'{"stdout":{"data":"eA=="}}', 0),
                            (b'{"exit":{"exitCode":1}} {"exit":{}}', 0),
                            (b'{"exit":{"exitCode":true}}', 0),
                            (b'{"exit":{"exitCode":1,"exitCode":0}}', 0),
                            (b'{"exit":{}} {"stderr":{"data":""}}', 0),
                            (b'{"stderr":{}}' * (stream.MAX_STREAM // 10 + 1), 0)):
            with self.subTest(status=status, length=len(raw)), self.assertRaises(stream.ExecStreamError):
                stream.terminal_event(raw, status)

    def test_only_allowlisted_failure_stage_leaves_stdout(self):
        def event(value):
            return json.dumps({'stdout': {'data': base64.b64encode(value).decode()}}).encode()
        raw = event(b'private output\nOCE installation: FAIL (failed step: render)\n') + b'{"exit":{"exitCode":1}}'
        self.assertEqual(stream.terminal_event(raw, 0), stream.ExecExit(1, 'render'))
        raw = event(b'OCE installation: FAIL (failed step: private-secret)\n') + b'{"exit":{"exitCode":1}}'
        self.assertEqual(stream.terminal_event(raw, 0), stream.ExecExit(1))
        raw = event(b'OCE installation: FAIL (failed step: render)\n') + b'{"exit":{}}'
        self.assertEqual(stream.terminal_event(raw, 0), stream.ExecExit(0))

    def test_transport_keeps_token_out_of_arguments_and_reads_remote_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / 'grpcurl'
            binary.write_text('''#!/usr/bin/env python3
import json, os, sys
assert os.environ.get("OCE_EXEC_TOKEN") == "private-example-token"
assert "OCE_OTHER_SECRET" not in os.environ
assert "private-example-token" not in " ".join(sys.argv)
assert "authorization: Bearer ${OCE_EXEC_TOKEN}" in sys.argv
request = json.load(sys.stdin)
assert request["sandbox"] == "oce-attempt-123"
assert request["workspace_scope"]["workspace"] == "default"
assert request["command"] == ["/bin/true"]
print(json.dumps({"stdout": {"data": "c2FuZGJveCBvdXRwdXQ="}}))
print(json.dumps({"exit": {"exitCode": 3}}))
''')
            binary.chmod(0o700)
            client = stream.GrpcExec('test-gateway', 'https://gateway.example.test:443',
                                     lambda: 'private-example-token', binary=str(binary), timeout=5)
            with mock.patch.dict(os.environ, {'OCE_OTHER_SECRET': 'must-not-inherit'}):
                result = client.exec('test-gateway', 'oce-attempt-123', '/sandbox/oce-workspace',
                                     {'OCE_PREFIX': 'fs1'}, ['/bin/true'])
            self.assertEqual(result, stream.ExecExit(3))
            with self.assertRaises(stream.ExecStreamError):
                client.exec('oce-tests', 'oce-attempt-123', '/sandbox/oce-workspace', {}, ['/bin/true'])

    def test_get_sandbox_uses_only_the_named_workspace_and_fixed_method(self):
        client = stream.GrpcExec('test-gateway', 'https://gateway.example.test', lambda: 'token', timeout=30)
        response = b'{"sandbox":{"metadata":{"name":"oc-0123456789abcdef"}}}'
        with mock.patch.object(client, '_invoke', return_value=(response, 0)) as invoke:
            result = client.get_sandbox('test-gateway', 'oce-tenant', 'oc-0123456789abcdef')
            self.assertEqual(result['metadata']['name'], 'oc-0123456789abcdef')
            self.assertEqual(invoke.call_args.args[0], 'GetSandbox')
            self.assertEqual(invoke.call_args.args[1]['workspace_scope'], {'workspace': 'oce-tenant'})
        with mock.patch.object(client, '_invoke', return_value=(b'{"sandbox":{},"sandbox":{}}', 0)):
            with self.assertRaises(stream.ExecStreamError):
                client.get_sandbox('test-gateway', 'oce-tenant', 'oc-0123456789abcdef')
        with self.assertRaises(stream.ExecStreamError):
            client.get_sandbox('oce-tests', 'oce-tenant', 'oc-0123456789abcdef')

    def test_oversized_stream_is_aborted(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / 'grpcurl'
            binary.write_text('#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\nsys.stdout.write("x" * 2100000)\n')
            binary.chmod(0o700)
            client = stream.GrpcExec('test-gateway', 'https://gateway.example.test',
                                     lambda: 'temporary-token', binary=str(binary), timeout=5)
            with self.assertRaises(stream.ExecStreamError):
                client.exec('test-gateway', 'oce-attempt-123', '/sandbox/oce-workspace', {}, ['/bin/true'])

    def test_invalid_or_untrusted_endpoints_are_rejected(self):
        for endpoint in ('http://gateway.example.test', 'https://user:pass@gateway.example.test',
                         'https://gateway.example.test/path'):
            with self.subTest(endpoint=endpoint), self.assertRaises(stream.ExecStreamError):
                stream.GrpcExec('test-gateway', endpoint, lambda: 'token')


if __name__ == '__main__':
    unittest.main()
