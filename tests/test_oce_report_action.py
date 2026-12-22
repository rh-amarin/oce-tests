#!/usr/bin/env python3
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_report_action as action
from test_oce_gate_controller import GateControllerTests
from test_oce_issue_reporter import Store
from test_oce_manifest import sample


class ReportActionTests(unittest.TestCase):
    def test_exactly_one_run_marker_is_required(self):
        pr = {'number': 11, 'body': '<!-- oce-run:issue-7-grant-8 -->'}
        self.assertEqual(action.run_id_for(pr, 11), 'issue-7-grant-8')
        for body in ('', pr['body'] + pr['body'], '<!-- oce-run:issue-x-grant-8 -->'):
            with self.assertRaises(action.ActionError):
                action.run_id_for({**pr, 'body': body}, 11)
        with self.assertRaises(action.ActionError):
            action.run_id_for(pr, 12)

    def test_fetches_only_the_journal_bound_candidate_and_rechecks_ref(self):
        manifest = sample()
        base = manifest['source_commit']
        candidate = 'b' * 40 if base != 'b' * 40 else 'c' * 40
        branch = 'oce-candidate/issue-7-grant-8-attempt-2'
        run = {'manifest': {'inputs': manifest}, 'attempts': [{'status': 'fail', 'candidate_sha': base},
               {'status': 'fail', 'candidate_sha': candidate}],
               'candidates': {'2': {'state': 'ready', 'ordinal': 2, 'branch': branch, 'candidate_sha': candidate}}}
        state = {'runs': {'issue-7-grant-8': run}}
        api = mock.Mock()
        api.ref_head.return_value = candidate
        with mock.patch('oce_report_action.subprocess.run', return_value=SimpleNamespace(returncode=0)) as run_git:
            action.fetch_candidate('/tmp/protected-repo', state, 'issue-7-grant-8', api, '/tmp/askpass')
            args = run_git.call_args.args[0]
            self.assertEqual(args[-2], action.REMOTE)
            self.assertEqual(args[-1], 'refs/heads/' + branch)
            self.assertEqual(run_git.call_args.kwargs['env']['GIT_ASKPASS'], '/tmp/askpass')
        self.assertEqual(api.ref_head.call_count, 2)
        api.ref_head.side_effect = [candidate, base]
        with mock.patch('oce_report_action.subprocess.run', return_value=SimpleNamespace(returncode=0)):
            with self.assertRaises(action.ActionError):
                action.fetch_candidate('/tmp/protected-repo', state, 'issue-7-grant-8', api, '/tmp/askpass')
        run['attempts'][-1]['status'] = 'pass'
        with mock.patch('oce_report_action.subprocess.run') as run_git:
            action.fetch_candidate('/tmp/protected-repo', state, 'issue-7-grant-8', api, '/tmp/askpass')
            run_git.assert_not_called()


class MergeObservationTests(unittest.TestCase):
    git = GateControllerTests.git
    journal = GateControllerTests.journal

    def setUp(self):
        GateControllerTests.setUp(self)
        self.j['runs'][self.run_id]['grant'].update({'issue_id': 7, 'grant_id': 8})
        self.pr['state'], self.pr['merged'] = 'closed', True
        self.store = Store(self.j)

    def test_merge_observation_wins_race_and_is_idempotent(self):
        state = action.observe_merge(str(self.repo.resolve()), self.store, self.run_id, self.pr,
                                     app_author_id=42, authorize=lambda _grant: True)
        self.assertEqual(state['runs'][self.run_id]['state'], 'finalizing')
        self.assertEqual(state['runs'][self.run_id]['merge_sha'], self.merge)
        again = action.observe_merge(str(self.repo.resolve()), self.store, self.run_id, self.pr,
                                     app_author_id=42, authorize=lambda _grant: True)
        self.assertEqual(again, state)

    def test_changed_merge_or_revoked_grant_is_not_recorded(self):
        self.pr['merge_commit_sha'] = self.head
        with self.assertRaises(action.ActionError):
            action.observe_merge(str(self.repo.resolve()), self.store, self.run_id, self.pr,
                                 app_author_id=42, authorize=lambda _grant: True)
        self.pr['merge_commit_sha'] = self.merge
        with self.assertRaises(action.ActionError):
            action.observe_merge(str(self.repo.resolve()), self.store, self.run_id, self.pr,
                                 app_author_id=42, authorize=lambda _grant: False)
        self.assertEqual(self.store.state['runs'][self.run_id]['state'], 'awaiting_merge')


if __name__ == '__main__':
    unittest.main()
