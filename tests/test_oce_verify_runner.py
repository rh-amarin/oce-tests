#!/usr/bin/env python3
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_verifier
import oce_verify_runner as runner


class ProtectedRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        (self.root / 'agent-id').write_text('agent-1')
        (self.root / 'agent-namespace-id').write_text('namespace-1')

    def test_runs_trusted_chat_with_fresh_challenge(self):
        def run(args, **kwargs):
            self.assertEqual(args, ['bash', str(runner.ROOT / 'install-oce.sh'), 'chat'])
            env = kwargs['env']
            self.assertEqual(env['OCE_VERIFY_NAMESPACE'], 'namespace-1')
            self.assertEqual(env['OCE_VERIFY_AGENT'], 'agent-1')
            self.assertTrue(env['OCE_VERIFY_TOKEN'].startswith('OCE_READY_'))
            (self.root / 'agent-result.json').write_text(json.dumps({
                'runId': 'turn-1', 'outcome': {'status': 'ok',
                'terminalReply': {'text': env['OCE_VERIFY_TOKEN']}}}))
            return SimpleNamespace(returncode=0)
        self.assertEqual(runner.verify(str(self.root), run=run)['result'], 'pass')

    def test_stale_success_cannot_satisfy_failed_fresh_turn(self):
        (self.root / 'agent-result.json').write_text('{"old":"success"}')
        def run(_args, **_kwargs):
            self.assertFalse((self.root / 'agent-result.json').exists())
            return SimpleNamespace(returncode=1)
        with self.assertRaises(oce_verifier.VerificationError):
            runner.verify(str(self.root), run=run)

    def test_missing_identity_does_not_run(self):
        (self.root / 'agent-id').unlink()
        def run(*_args, **_kwargs):
            self.fail('transport was called')
        with self.assertRaises(oce_verifier.VerificationError):
            runner.verify(str(self.root), run=run)


if __name__ == '__main__':
    unittest.main()
