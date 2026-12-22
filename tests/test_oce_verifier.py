#!/usr/bin/env python3
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_verifier as verifier


class VerifierTests(unittest.TestCase):
    def test_submits_a_fresh_challenge_to_the_requested_agent(self):
        prompts = []
        def submit(namespace, agent, prompt):
            self.assertEqual((namespace, agent), ('namespace-1', 'agent-1'))
            prompts.append(prompt)
            return {'runId': 'turn-1', 'outcome': {'runId': 'turn-1', 'status': 'ok',
                    'terminalReply': {'text': prompt.split()[-1]}}}
        first = verifier.verify_agent_turn('namespace-1', 'agent-1', submit)
        second = verifier.verify_agent_turn('namespace-1', 'agent-1', submit)
        self.assertNotEqual(prompts[0], prompts[1])
        self.assertEqual(first['result'], 'pass')
        self.assertEqual(first['run_id'], 'turn-1')
        self.assertNotIn(prompts[0].split()[-1], str(first))
        self.assertNotEqual(first['challenge_sha256'], second['challenge_sha256'])

    def test_replayed_fixed_success_is_not_a_pass(self):
        def submit(_namespace, _agent, _prompt):
            return {'runId': 'x', 'outcome': {'status': 'ok', 'terminalReply': {'text': 'OCE_READY'}}}
        with self.assertRaises(verifier.VerificationError):
            verifier.verify_agent_turn('n', 'a', submit)

    def test_rejects_mismatched_run_and_failed_outcome(self):
        def mismatch(_n, _a, prompt):
            return {'runId': 'one', 'outcome': {'runId': 'two', 'status': 'ok',
                    'terminalReply': {'text': prompt}}}
        def failed(_n, _a, prompt):
            return {'runId': 'one', 'outcome': {'status': 'error', 'terminalReply': {'text': prompt}}}
        for submit in (mismatch, failed):
            with self.subTest(submit=submit), self.assertRaises(verifier.VerificationError):
                verifier.verify_agent_turn('n', 'a', submit)

    def test_transport_secrets_are_not_returned_in_error(self):
        def submit(_n, _a, _prompt):
            raise RuntimeError('private credential material')
        with self.assertRaises(verifier.VerificationError) as error:
            verifier.verify_agent_turn('n', 'a', submit)
        self.assertNotIn('private credential', str(error.exception))

    def test_invalid_identity_does_not_call_transport(self):
        submit = mock.Mock()
        with self.assertRaises(verifier.VerificationError):
            verifier.verify_agent_turn('', 'a', submit)
        submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
