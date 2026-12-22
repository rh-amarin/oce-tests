#!/usr/bin/env python3
import pathlib
import hashlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_oce_manifest import sample as sample_manifest
import oce_coordinator as c


def grant(issue, event):
    return {'repository_id': 1, 'issue_id': issue, 'issue_number': issue, 'grant_id': event,
            'actor_id': 10, 'request_sha256': 'x', 'request': {'oce_channel': 'latest'}}


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        self.s = c.accept(c.initial_state(), 'one', grant(1, 11))

    def test_duplicate_grant_is_idempotent_but_issue_cannot_repeat(self):
        self.assertEqual(self.s, c.accept(self.s, 'one', grant(1, 11)))
        with self.assertRaises(c.CoordinationError):
            c.accept(self.s, 'two', grant(1, 12))

    def test_queue_is_ordered_and_cluster_ownership_exclusive(self):
        self.s = c.accept(self.s, 'two', grant(2, 12))
        with self.assertRaises(c.CoordinationError):
            c.claim(self.s, 'two', 'worker-b')
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        with self.assertRaises(c.CoordinationError):
            c.claim(self.s, 'two', 'worker-b')

    def test_reservations_cannot_exceed_three_or_reuse_execution_id(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        for n in range(1, 4):
            candidate = 'a' * 40 if n == 1 else ('b' if n == 2 else 'c') * 40
            self.s = c.reserve_attempt(self.s, 'one', 'worker-a', 1, f'exec-{n}', candidate)
            with self.assertRaises(c.CoordinationError):
                c.reserve_attempt(self.s, 'one', 'worker-a', 1, f'exec-{n}', 'sha')
            self.s = c.finish_attempt(self.s, 'one', 'worker-a', 1, f'exec-{n}', 'fail')
            if n < 3:
                self.s = c.cleanup(self.s, 'one', 'worker-a', 1, True, retry=True)
                next_sha = ('b' if n == 1 else 'c') * 40
                self.s = c.reserve_candidate(self.s, 'one', 'worker-a', 1, next_sha)
                record = self.s['runs']['one']['candidates'][str(n + 1)]
                self.s = c.record_candidate(self.s, 'one', 'worker-a', 1, n + 1, record['branch'], next_sha)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(self.s, 'one', 'worker-a', 1, True, retry=True)
        self.s = c.cleanup(self.s, 'one', 'worker-a', 1, True)
        self.assertEqual(len(self.s['runs']['one']['attempts']), 3)
        self.assertIsNone(self.s['owner'])

    def test_uncertain_cleanup_blocks_next_run(self):
        self.s = c.accept(self.s, 'two', grant(2, 12))
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        self.s = c.reserve_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'sha')
        self.s = c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'inconclusive')
        self.s = c.cleanup(self.s, 'one', 'worker-a', 1, False)
        with self.assertRaises(c.CoordinationError):
            c.claim(self.s, 'two', 'worker-b')
        self.s = c.cleanup(self.s, 'one', 'worker-a', 1, True)
        self.s = c.claim(self.s, 'two', 'worker-b')
        self.assertEqual(self.s['owner']['generation'], 2)
        with self.assertRaises(c.CoordinationError):
            c.reserve_attempt(self.s, 'two', 'worker-a', 1, 'old', 'sha')

    def test_aborted_preparation_cannot_retry_without_a_failed_attempt(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        self.s = c.abort_preparation(self.s, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(self.s, 'one', 'worker-a', 1, True, retry=True)

    def test_one_issue_has_one_recorded_pr(self):
        state = c.claim(self.s, 'one', 'worker-a')
        state = c.record_pr(state, 'one', 'worker-a', 1, 21, 'oce-agent/issue-1')
        self.assertEqual(c.record_pr(state, 'one', 'worker-a', 1, 21, 'oce-agent/issue-1'), state)
        with self.assertRaises(c.CoordinationError):
            c.record_pr(state, 'one', 'worker-a', 1, 22, 'oce-agent/issue-1')
        with self.assertRaises(c.CoordinationError):
            c.record_pr(state, 'one', 'worker-a', 1, 21, 'other')

    def test_publication_merge_and_report_are_ordered_and_idempotent(self):
        state = c.claim(self.s, 'one', 'worker-a')
        state = c.record_pr(state, 'one', 'worker-a', 1, 21, 'oce-agent/issue-1')
        with self.assertRaises(c.CoordinationError):
            c.record_publication(state, 'one', 21, 'a' * 40, 8)
        state = c.abort_preparation(state, 'one', 'worker-a', 1)
        state = c.cleanup(state, 'one', 'worker-a', 1, True)
        state = c.record_publication(state, 'one', 21, 'a' * 40, 8)
        self.assertEqual(c.record_publication(state, 'one', 21, 'a' * 40, 8), state)
        with self.assertRaises(c.CoordinationError):
            c.record_merge(state, 'one', 21, 'b' * 40, 'c' * 40)
        state = c.record_merge(state, 'one', 21, 'a' * 40, 'c' * 40)
        self.assertEqual(c.record_merge(state, 'one', 21, 'a' * 40, 'c' * 40), state)
        with self.assertRaises(c.CoordinationError):
            c.complete(state, 'one', 123)
        state = c.reserve_report(state, 'one', 'd' * 64)
        with self.assertRaises(c.CoordinationError):
            c.reserve_report(state, 'one', 'd' * 64)
        state = c.complete(state, 'one', 123)
        self.assertEqual(c.complete(state, 'one', 123), state)
        self.assertEqual(state['runs']['one']['state'], 'complete')

    def test_revocation_blocks_publication_and_merge_observation(self):
        state = c.claim(self.s, 'one', 'worker-a')
        state = c.record_pr(state, 'one', 'worker-a', 1, 21, 'oce-agent/issue-1')
        state = c.abort_preparation(state, 'one', 'worker-a', 1)
        state = c.cleanup(state, 'one', 'worker-a', 1, True)
        state = c.record_publication(state, 'one', 21, 'a' * 40, 8)
        state = c.interrupt(state, 'one', 'revoked')
        with self.assertRaises(c.CoordinationError):
            c.record_merge(state, 'one', 21, 'a' * 40, 'c' * 40)

    def test_manifest_is_required_and_cannot_change(self):
        state = c.claim(self.s, 'one', 'worker-a')
        with self.assertRaises(c.CoordinationError):
            c.reserve_attempt(state, 'one', 'worker-a', 1, 'exec', 'sha')
        state = c.pin_manifest(state, 'one', 'worker-a', 1, sample_manifest())
        changed = sample_manifest()
        changed['openshell_version'] = 'v9.9.9'
        with self.assertRaises(c.CoordinationError):
            c.pin_manifest(state, 'one', 'worker-a', 1, changed)

    def test_revocation_prevents_retries_and_keeps_lock_until_cleanup(self):
        self.s = c.accept(self.s, 'two', grant(2, 12))
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        self.s = c.reserve_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'sha')
        self.s = c.interrupt(self.s, 'one', 'revoked')
        with self.assertRaises(c.CoordinationError):
            c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'pass')
        self.s = c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'inconclusive')
        self.s = c.cleanup(self.s, 'one', 'worker-a', 1, False)
        with self.assertRaises(c.CoordinationError):
            c.claim(self.s, 'two', 'worker-b')
        self.s = c.cleanup(self.s, 'one', 'worker-a', 1, True)
        self.assertEqual(self.s['runs']['one']['state'], 'revoked')
        self.assertIsNone(self.s['owner'])

    def test_interrupt_cannot_bypass_uncertain_gateway_creation(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.reserve_gateway_creation(self.s, 'one', 'worker-a', 1)
        self.s = c.interrupt(self.s, 'one', 'cancelled')
        self.s = c.abort_preparation(self.s, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(self.s, 'one', 'worker-a', 1, True)

    def test_ephemeral_credential_must_be_revoked_before_releasing_lock(self):
        state = c.claim(self.s, 'one', 'worker-a')
        manifest = sample_manifest()
        manifest['openshell_gateway_id'] = 'TestGateway12345'
        state = c.pin_manifest(state, 'one', 'worker-a', 1, manifest)
        state = c.record_gateway(state, 'one', 'worker-a', 1, 'SharedGateway123')
        state = c.reserve_attempt(state, 'one', 'worker-a', 1, 'exec', 'sha')
        with self.assertRaises(c.CoordinationError):
            c.reserve_credential(state, 'one', 'worker-a', 1, 'exec', 'SharedGateway123', 'oce-attempt-one')
        state = c.reserve_credential(state, 'one', 'worker-a', 1, 'exec', 'TestGateway12345', 'oce-attempt-one')
        state = c.record_credential(state, 'one', 'worker-a', 1, 'exec', 'Account12345678', '12345678-1234-1234-1234-123456789abc')
        state = c.finish_attempt(state, 'one', 'worker-a', 1, 'exec', 'inconclusive')
        with self.assertRaises(c.CoordinationError):
            c.cleanup(state, 'one', 'worker-a', 1, True)
        state = c.clear_credential(state, 'one', 'worker-a', 1, 'exec', True)
        state = c.cleanup(state, 'one', 'worker-a', 1, True)
        self.assertIsNone(state['owner'])
        self.assertEqual(state['runs']['one']['attempts'][0]['credential']['state'], 'revoked')

    def test_only_allowlisted_failure_stage_can_be_journaled(self):
        state = c.claim(self.s, 'one', 'worker-a')
        state = c.pin_manifest(state, 'one', 'worker-a', 1, sample_manifest())
        state = c.reserve_attempt(state, 'one', 'worker-a', 1, 'exec', 'sha')
        with self.assertRaises(c.CoordinationError):
            c.finish_attempt(state, 'one', 'worker-a', 1, 'exec', 'fail', {'failed_step': 'private-secret'})
        state = c.finish_attempt(state, 'one', 'worker-a', 1, 'exec', 'fail', {'failed_step': 'render'})
        self.assertEqual(state['runs']['one']['attempts'][-1]['failure'], {'failed_step': 'render'})

    def test_unknown_credential_creation_keeps_lock_until_reconciled(self):
        state = c.claim(self.s, 'one', 'worker-a')
        manifest = sample_manifest()
        manifest['openshell_gateway_id'] = 'TestGateway12345'
        state = c.pin_manifest(state, 'one', 'worker-a', 1, manifest)
        state = c.reserve_attempt(state, 'one', 'worker-a', 1, 'exec', 'sha')
        state = c.reserve_credential(state, 'one', 'worker-a', 1, 'exec', 'TestGateway12345', 'oce-attempt-one')
        state = c.finish_attempt(state, 'one', 'worker-a', 1, 'exec', 'inconclusive')
        with self.assertRaises(c.CoordinationError):
            c.cleanup(state, 'one', 'worker-a', 1, True)
        with self.assertRaises(c.CoordinationError):
            c.clear_credential(state, 'one', 'worker-a', 1, 'exec', False)

    def test_relay_must_be_removed_before_releasing_lock(self):
        state = c.claim(self.s, 'one', 'worker-a')
        manifest = sample_manifest()
        manifest['openshell_gateway_id'] = 'TestGateway12345'
        state = c.pin_manifest(state, 'one', 'worker-a', 1, manifest)
        state = c.reserve_attempt(state, 'one', 'worker-a', 1, 'exec', 'sha')
        state = c.reserve_credential(state, 'one', 'worker-a', 1, 'exec', 'TestGateway12345', 'oce-attempt-one')
        state = c.record_credential(state, 'one', 'worker-a', 1, 'exec', 'Account12345678', '12345678-1234-1234-1234-123456789abc')
        ns = 'oce-relay-' + hashlib.sha256(b'exec').hexdigest()[:16]
        state = c.reserve_relay(state, 'one', 'worker-a', 1, 'exec', ns, ns + '.apps.example.test')
        state = c.record_relay_namespace(state, 'one', 'worker-a', 1, 'exec', 'NamespaceUID12345')
        state = c.record_relay(state, 'one', 'worker-a', 1, 'exec')
        state = c.finish_attempt(state, 'one', 'worker-a', 1, 'exec', 'inconclusive')
        state = c.clear_credential(state, 'one', 'worker-a', 1, 'exec', True)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(state, 'one', 'worker-a', 1, True)
        state = c.clear_relay(state, 'one', 'worker-a', 1, 'exec', True)
        state = c.cleanup(state, 'one', 'worker-a', 1, True)
        self.assertIsNone(state['owner'])

    def test_runtime_gateway_is_reserved_and_removed_before_publication(self):
        state = c.claim(self.s, 'one', 'worker-a')
        name = 'oce-runtime-' + hashlib.sha256(b'one').hexdigest()[:16]
        state = c.reserve_test_gateway(state, 'one', 'worker-a', 1, name)
        state = c.record_test_gateway(state, 'one', 'worker-a', 1, 'TestGateway12345')
        state = c.ready_test_gateway(state, 'one', 'worker-a', 1, 'TestGateway12345', 'v1.2.3', 'build-1', 'openshell-0123456789abcdef', 'Cluster12345678')
        state = c.abort_preparation(state, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(state, 'one', 'worker-a', 1, True)
        state = c.clear_test_gateway(state, 'one', 'worker-a', 1, 'TestGateway12345', True)
        state = c.cleanup(state, 'one', 'worker-a', 1, True)
        self.assertIsNone(state['owner'])

    def test_unknown_runtime_gateway_creation_blocks_cleanup(self):
        state = c.claim(self.s, 'one', 'worker-a')
        name = 'oce-runtime-' + hashlib.sha256(b'one').hexdigest()[:16]
        state = c.reserve_test_gateway(state, 'one', 'worker-a', 1, name)
        state = c.abort_preparation(state, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(state, 'one', 'worker-a', 1, True)

    def test_gateway_creation_is_reserved_once_and_uncertainty_blocks_release(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        self.s = c.reserve_gateway_creation(self.s, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.reserve_gateway_creation(self.s, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.reserve_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'sha')
        self.s = c.abort_preparation(self.s, 'one', 'worker-a', 1)
        with self.assertRaises(c.CoordinationError):
            c.cleanup(self.s, 'one', 'worker-a', 1, True)

    def test_verified_gateway_id_cannot_be_replaced(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        self.s = c.record_gateway(self.s, 'one', 'worker-a', 1, 'gw-1')
        with self.assertRaises(c.CoordinationError):
            c.record_gateway(self.s, 'one', 'worker-a', 1, 'gw-2')

    def test_pass_requires_evidence_bound_to_attempt_and_manifest(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        manifest = sample_manifest()
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, manifest)
        self.s = c.reserve_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'sha')
        with self.assertRaises(c.CoordinationError):
            c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'pass')
        proof = {'candidate_sha': 'wrong', 'manifest_sha256': self.s['runs']['one']['manifest']['sha256'],
                 'agent_run_id': 'turn', 'challenge_sha256': 'e' * 64,
                'agent_id': 'agent-123', 'namespace_id': 'namespace-123',
                'runtime_image_id': 'sha256:' + 'a' * 64, 'runtime_pod_uid': 'PodUID123',
                'runtime_sandbox_id': 'Sandbox123', 'runtime_namespace': 'openshell-0123456789abcdef-oce-tenant',
                 'controller_image': manifest['controller_image'], 'runtime_image': manifest['runtime_image'],
                 'openshell_version': manifest['openshell_version'], 'openshell_build': manifest['openshell_build']}
        with self.assertRaises(c.CoordinationError):
            c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'pass', proof)
        proof['candidate_sha'] = 'sha'
        incomplete = dict(proof)
        del incomplete['runtime_image_id']
        with self.assertRaises(c.CoordinationError):
            c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'pass', incomplete)
        result = c.finish_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'pass', proof)
        self.assertEqual(result['runs']['one']['attempts'][0]['evidence'], proof)

    def test_cannot_manipulate_incorrect_owner_or_finish_unknown_attempt(self):
        self.s = c.claim(self.s, 'one', 'worker-a')
        self.s = c.pin_manifest(self.s, 'one', 'worker-a', 1, sample_manifest())
        with self.assertRaises(c.CoordinationError):
            c.reserve_attempt(self.s, 'one', 'attacker', 1, 'exec', 'sha')
        self.s = c.reserve_attempt(self.s, 'one', 'worker-a', 1, 'exec', 'sha')
        with self.assertRaises(c.CoordinationError):
            c.finish_attempt(self.s, 'one', 'worker-a', 1, 'another', 'pass')


if __name__ == '__main__':
    unittest.main()
