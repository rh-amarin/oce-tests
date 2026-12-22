#!/usr/bin/env python3
import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_github_gate as g


class GithubGateTests(unittest.TestCase):
    def setUp(self):
        self.head, self.base = 'a' * 40, 'b' * 40
        repo = {'full_name': 'rh-amarin/oce-tests'}
        self.pr = {'state': 'open', 'draft': False, 'merged': False, 'mergeable': True,
                   'user': {'id': 42}, 'head': {'ref': 'oce-agent/issue-7', 'sha': self.head, 'repo': repo},
                   'base': {'ref': 'main', 'sha': self.base, 'repo': repo}}
        self.check = {'name': 'checks', 'id': 12, 'app': {'id': 99}, 'head_sha': self.head,
                      'status': 'completed', 'conclusion': 'success'}
        self.args = {'issue': 7, 'expected_head': self.head, 'expected_base': self.base,
                     'app_author_id': 42, 'required_checks': {'checks': 99},
                     'check_runs': [self.check], 'authorized': True}

    def test_exact_ready_pr_and_app_bound_check_pass(self):
        self.assertTrue(g.preflight(self.pr, **self.args))

    def test_stale_or_unready_pr_fails(self):
        for change in ({'draft': True}, {'mergeable': None}, {'merged': True}, {'state': 'closed'}):
            pr = copy.deepcopy(self.pr)
            pr.update(change)
            with self.assertRaises(g.GateError):
                g.preflight(pr, **self.args)
        pr = copy.deepcopy(self.pr)
        pr['base']['sha'] = 'c' * 40
        with self.assertRaises(g.GateError):
            g.preflight(pr, **self.args)

    def test_checks_must_match_exact_head_and_app(self):
        for field, value in [('head_sha', 'c' * 40), ('app', {'id': 100})]:
            check = copy.deepcopy(self.check)
            check[field] = value
            with self.assertRaises(g.GateError):
                g.preflight(self.pr, **{**self.args, 'check_runs': [check]})

    def test_latest_attempt_must_pass(self):
        later = {**self.check, 'id': 13, 'conclusion': 'failure'}
        with self.assertRaises(g.GateError):
            g.preflight(self.pr, **{**self.args, 'check_runs': [later, self.check]})

    def test_revocation_or_empty_requirements_fail(self):
        for change in ({'authorized': False}, {'required_checks': {}}):
            with self.assertRaises(g.GateError):
                g.preflight(self.pr, **{**self.args, **change})


class SnapshotTests(unittest.TestCase):
    def test_complete_paginated_checks(self):
        pages = [{'total_count': 2, 'check_runs': [{'id': 1}]},
                 {'total_count': 2, 'check_runs': [{'id': 2}]}]
        with mock.patch.object(g.GhSnapshot, '_api', return_value=pages):
            self.assertEqual(len(g.GhSnapshot().checks('a' * 40)), 2)

    def test_incomplete_or_duplicate_check_results_fail_closed(self):
        for pages in ([{'total_count': 2, 'check_runs': [{'id': 1}]}],
                      [{'total_count': 2, 'check_runs': [{'id': 1}, {'id': 1}]}],
                      [{'total_count': 1001, 'check_runs': []}]):
            with mock.patch.object(g.GhSnapshot, '_api', return_value=pages):
                with self.assertRaises(g.GateError):
                    g.GhSnapshot().checks('a' * 40)

    def test_pull_must_match_requested_number(self):
        with mock.patch.object(g.GhSnapshot, '_api', return_value={'number': 8}):
            with self.assertRaises(g.GateError):
                g.GhSnapshot().pull(7)


if __name__ == '__main__':
    unittest.main()
