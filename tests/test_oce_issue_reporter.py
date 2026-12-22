#!/usr/bin/env python3
import copy
from pathlib import Path
import sys
import subprocess
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_issue_reporter as reporter
import oce_publish
from test_oce_gate_controller import GateControllerTests


class Store:
    def __init__(self, value):
        self.state, self.version = copy.deepcopy(value), 0
    def read(self):
        return self.version, copy.deepcopy(self.state)
    def publish(self, parent, state):
        if parent != self.version:
            raise RuntimeError('conflict')
        self.version += 1
        self.state = copy.deepcopy(state)
        return self.version


class ReporterTests(unittest.TestCase):
    git = GateControllerTests.git
    journal = GateControllerTests.journal

    def setUp(self):
        GateControllerTests.setUp(self)
        run = self.j['runs'][self.run_id]
        run['state'], run['merge_sha'] = 'finalizing', self.merge
        run['grant'].update({'issue_id': 7, 'grant_id': 8})
        self.pr['state'], self.pr['merged'] = 'closed', True
        self.store = Store(self.j)
        self.api = mock.Mock()
        self.api.pull.return_value = self.pr
        self.comments = []
        self.api.comments.side_effect = lambda _issue: list(self.comments)
        self.body = None
        def create(issue, body):
            self.body = body
            self.comments.append({'id': 123, 'body': body, 'user': {'id': 42, 'type': 'Bot'}})
        self.api.create_comment.side_effect = create
        self.authorize = mock.Mock(return_value=True)

    def publish(self):
        return reporter.publish(str(self.repo.resolve()), self.store, self.run_id, self.api,
                                app_author_id=42, authenticated=True, authorize=self.authorize)

    def test_exact_merged_tree_is_reported_once_and_recorded(self):
        self.assertEqual(self.publish(), 123)
        self.assertEqual(self.store.state['runs'][self.run_id]['state'], 'complete')
        self.assertIn('**PASS**', self.body)
        self.assertEqual(self.publish(), 123)
        self.api.create_comment.assert_called_once()

    def test_lost_create_response_is_reconciled_without_duplicate(self):
        original = self.api.create_comment.side_effect
        def lost(issue, body):
            original(issue, body)
            raise TimeoutError()
        self.api.create_comment.side_effect = lost
        self.assertEqual(self.publish(), 123)
        self.api.create_comment.assert_called_once()

    def test_unknown_create_is_not_retried_until_comment_is_observed(self):
        def lost(_issue, body):
            self.body = body
            raise TimeoutError()
        self.api.create_comment.side_effect = lost
        with self.assertRaises(reporter.ReporterError):
            self.publish()
        self.assertEqual(self.store.state['runs'][self.run_id]['report']['state'], 'creating')
        with self.assertRaises(reporter.ReporterError):
            self.publish()
        self.api.create_comment.assert_called_once()
        self.comments.append({'id': 123, 'body': self.body, 'user': {'id': 42, 'type': 'Bot'}})
        self.assertEqual(self.publish(), 123)
        self.api.create_comment.assert_called_once()

    def test_untrusted_marker_or_wrong_merge_blocks_comment(self):
        self.comments.append({'id': 100, 'body': '<!-- oce-run:' + self.run_id + ' -->',
                              'user': {'id': 99, 'type': 'User'}})
        with self.assertRaises(reporter.ReporterError):
            self.publish()
        self.api.create_comment.assert_not_called()
        self.comments.clear()
        self.pr['head']['ref'] = 'another-branch'
        with self.assertRaises(reporter.ReporterError):
            self.publish()
        self.pr['head']['ref'] = 'oce-agent/issue-7'
        self.pr['merge_commit_sha'] = self.head
        with self.assertRaises(reporter.ReporterError):
            self.publish()
        self.api.create_comment.assert_not_called()

    def test_failed_candidate_is_linked_from_the_authenticated_issue_report(self):
        value = self.journal(False)
        value['runs'][self.run_id] = value['runs'].pop('run')
        run = value['runs'][self.run_id]
        run['grant'].update({'issue_id': 7, 'grant_id': 8})
        run['candidates'] = {'2': {'state': 'ready', 'ordinal': 2,
                                   'branch': 'oce-candidate/issue-7-grant-8-attempt-2',
                                   'candidate_sha': self.candidate}}
        dest = self.root / 'failed-publication'
        result = oce_publish.prepare(str(self.repo), self.base, value, self.run_id,
                                     'rh-amarin/oce-tests', 8, str(dest))
        self.git('fetch', '-q', str(dest), result['result_sha'])
        tree = self.git('rev-parse', result['result_sha'] + '^{tree}')
        merge = subprocess.check_output(['git', 'commit-tree', tree, '-p', self.base, '-p', result['result_sha']],
                                        cwd=self.repo, env=self.env, input=b'merge\n').decode().strip()
        run.update({'state': 'finalizing', 'interrupt': None, 'merge_sha': merge,
                    'pr': {'number': 11, 'branch': 'oce-agent/issue-7'},
                    'publication': {'pr_number': 11, 'result_sha': result['result_sha'], 'action_run': 8}})
        self.store = Store(value)
        self.pr['head']['sha'], self.pr['merge_commit_sha'] = result['result_sha'], merge
        self.api.ref_head.return_value = self.candidate
        self.assertEqual(self.publish(), 123)
        self.assertIn('**FAIL**', self.body)
        self.assertIn('https://github.com/rh-amarin/oce-tests/commit/' + self.candidate, self.body)
        self.assertIn('not verified', self.body)

    def test_revocation_before_write_keeps_reserved_intent(self):
        self.authorize.side_effect = [True, False]
        with self.assertRaises(reporter.ReporterError):
            self.publish()
        self.api.create_comment.assert_not_called()
        self.assertEqual(self.store.state['runs'][self.run_id]['report']['state'], 'creating')


if __name__ == '__main__':
    unittest.main()
