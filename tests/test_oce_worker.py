#!/usr/bin/env python3
import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator as c
import oce_manifest
import oce_worker
from test_oce_manifest import sample


class Store:
    def __init__(self):
        grant = {'repository_id': 1, 'issue_id': 7, 'issue_number': 7, 'grant_id': 8,
                 'actor_id': 9, 'request_sha256': 'x', 'request': {'oce_channel': 'latest'}}
        self.state = c.accept(c.initial_state(), 'run', grant)
        self.version = 0
    def read(self):
        return self.version, copy.deepcopy(self.state)
    def publish(self, parent, state):
        if parent != self.version:
            raise RuntimeError('conflict')
        self.version += 1
        self.state = copy.deepcopy(state)
        return self.version


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        self.manifest = sample()
        self.manifest['source_commit'] = self.base
        self.store = Store()
        self.adapters = mock.Mock()
        self.adapters.authorized.return_value = True
        self.adapters.ensure_pr.return_value = {'number': 11, 'branch': 'oce-agent/issue-7'}
        self.adapters.resolve.return_value = (self.manifest, str(self.repo))
        self.adapters.cleanup.return_value = True
        self.adapters.execute.return_value = 'completed'
        self.adapters.verify.side_effect = self.proof

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def proof(self, _repo, sha, manifest):
        return {'candidate_sha': sha, 'manifest_sha256': oce_manifest.identity(manifest),
                'agent_run_id': 'turn', 'challenge_sha256': 'e' * 64,
                'controller_image': manifest['controller_image'], 'runtime_image': manifest['runtime_image'],
                'openshell_version': manifest['openshell_version'], 'openshell_build': manifest['openshell_build']}

    def candidate(self, content):
        (self.repo / 'install-oce.sh').write_text(content)
        self.git('add', 'install-oce.sh')
        self.git('commit', '-qm', 'fix')
        return str(self.repo), self.git('rev-parse', 'HEAD')

    def test_resolution_journal_failure_still_attempts_cleanup(self):
        self.adapters.resolve.side_effect = ValueError('resolution failed')
        original = self.store.publish
        def fail_abort(parent, state):
            if state['runs']['run']['state'] == 'cleaning':
                raise RuntimeError('journal unavailable')
            return original(parent, state)
        self.store.publish = fail_abort
        with self.assertRaises(RuntimeError):
            oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.adapters.cleanup.assert_called_once()
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.publish.assert_not_called()

    def test_baseline_pass_publishes_only_after_cleanup(self):
        result = oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(result['state'], 'publishing')
        self.assertEqual(self.store.state['runs']['run']['attempts'][0]['status'], 'pass')
        self.assertIsNone(self.store.state['owner'])
        self.adapters.cleanup.assert_called_once()
        self.adapters.publish.assert_called_once()

    def test_failed_attempt_is_repaired_and_retested(self):
        repair = self.candidate('fixed\n')
        self.adapters.execute.side_effect = ['fail', 'completed']
        self.adapters.repair.return_value = repair
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        attempts = self.store.state['runs']['run']['attempts']
        self.assertEqual([x['status'] for x in attempts], ['fail', 'pass'])
        self.assertEqual(attempts[1]['candidate_sha'], repair[1])
        self.assertEqual(self.adapters.cleanup.call_count, 2)

    def test_failed_cleanup_blocks_retry_and_publication(self):
        self.adapters.execute.return_value = 'fail'
        self.adapters.cleanup.return_value = False
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'cleanup_blocked')
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.repair.assert_not_called()
        self.adapters.publish.assert_not_called()

    def test_three_failed_attempts_do_not_launch_a_fourth(self):
        one = self.candidate('fix one\n')
        two = self.candidate('fix two\n')
        self.adapters.execute.return_value = 'fail'
        self.adapters.repair.side_effect = [one, two]
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(len(self.store.state['runs']['run']['attempts']), 3)
        self.assertEqual(self.adapters.execute.call_count, 3)
        self.assertEqual(self.adapters.repair.call_count, 2)

    def test_missing_verifier_proof_cannot_be_a_pass(self):
        self.adapters.verify.side_effect = None
        self.adapters.verify.return_value = {}
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(self.store.state['runs']['run']['attempts'][0]['status'], 'inconclusive')

    def test_revocation_after_failed_attempt_stops_before_repair(self):
        self.adapters.execute.return_value = 'fail'
        self.adapters.authorized.side_effect = [True, True, True, False]
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'revoked')
        self.adapters.repair.assert_not_called()
        self.adapters.publish.assert_not_called()
        self.assertIsNone(self.store.state['owner'])


if __name__ == '__main__':
    unittest.main()
