#!/usr/bin/env python3
import copy
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import oce_gate_controller as gate
import oce_publish
from test_oce_publish import PublicationTests


class GateControllerTests(unittest.TestCase):
    git = PublicationTests.git
    journal = PublicationTests.journal

    def setUp(self):
        PublicationTests.setUp(self)
        self.run_id = 'issue-7-grant-8'
        self.j = self.journal(True)
        self.j['runs'][self.run_id] = self.j['runs'].pop('run')
        dest = self.root / 'publication'
        result = oce_publish.prepare(str(self.repo), self.base, self.j, self.run_id,
                                     'rh-amarin/oce-tests', 8, str(dest))
        self.result = result
        self.git('fetch', '-q', str(dest), result['result_sha'])
        self.head = result['result_sha']
        tree = self.git('rev-parse', self.head + '^{tree}')
        self.merge = subprocess.check_output(['git', 'commit-tree', tree, '-p', self.base, '-p', self.head],
                                             cwd=self.repo, env=self.env, input=b'merge\n').decode().strip()
        run = self.j['runs'][self.run_id]
        run.update({'state': 'awaiting_merge', 'interrupt': None,
                    'pr': {'number': 11, 'branch': 'oce-agent/issue-7'},
                    'publication': {'pr_number': 11, 'result_sha': self.head, 'action_run': 8}})
        repo = {'full_name': 'rh-amarin/oce-tests'}
        self.pr = {'number': 11, 'state': 'open', 'draft': False, 'merged': False, 'mergeable': True,
                   'user': {'id': 42}, 'body': '<!-- oce-run:' + self.run_id + ' -->',
                   'head': {'ref': 'oce-agent/issue-7', 'sha': self.head, 'repo': repo},
                   'base': {'ref': 'main', 'sha': self.base, 'repo': repo}, 'merge_commit_sha': self.merge}
        self.checks = [{'name': 'checks', 'id': 12, 'app': {'id': 99}, 'head_sha': self.head,
                        'status': 'completed', 'conclusion': 'success'}]

    def assess(self):
        return gate.assess(str(self.repo), self.j, self.run_id, self.pr, self.checks,
                           app_author_id=42, required_checks={'checks': 99}, journal_authenticated=True,
                           authorize=mock.Mock(return_value=True))

    def test_exact_published_tree_and_passing_evidence(self):
        self.assertEqual(self.assess()['result'], 'pass')

    def test_changed_merge_parent_is_rejected(self):
        self.pr['merge_commit_sha'] = self.head
        with self.assertRaises(gate.ControllerError): self.assess()

    def test_unbound_action_run_or_failed_attempt_is_rejected(self):
        self.j['runs'][self.run_id]['publication']['action_run'] = 999
        with self.assertRaises(gate.ControllerError): self.assess()
        self.j['runs'][self.run_id]['publication']['action_run'] = 8
        self.j['runs'][self.run_id]['attempts'][-1]['status'] = 'fail'
        with self.assertRaises(gate.ControllerError): self.assess()

    def test_wrong_pr_identity_or_failed_check_is_rejected(self):
        self.pr['user']['id'] = 77
        with self.assertRaises(gate.ControllerError): self.assess()
        self.pr['user']['id'] = 42
        self.checks[0]['conclusion'] = 'failure'
        with self.assertRaises(gate.ControllerError): self.assess()


if __name__ == '__main__':
    unittest.main()
