#!/usr/bin/env python3
import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_github_pr as pr


def record():
    return {'number': 11, 'state': 'open', 'draft': True, 'user': {'id': 42},
            'body': '<!-- oce-run:issue-7-grant-8 -->\n',
            'head': {'ref': 'oce-agent/issue-7', 'repo': {'full_name': 'rh-amarin/oce-tests'}},
            'base': {'ref': 'main', 'repo': {'full_name': 'rh-amarin/oce-tests'}}}


class PullRequestTests(unittest.TestCase):
    def test_existing_matching_pr_is_reused(self):
        api = mock.Mock()
        api.find_open.return_value = [record()]
        self.assertEqual(pr.ensure(api, 7, 'issue-7-grant-8', 42), {'number': 11, 'branch': 'oce-agent/issue-7'})
        api.create.assert_not_called()

    def test_new_pr_is_draft_and_scoped_to_own_repo(self):
        api = mock.Mock()
        api.find_open.return_value = []
        api.create.return_value = record()
        pr.ensure(api, 7, 'issue-7-grant-8', 42)
        repo, body = api.create.call_args.args
        self.assertEqual(repo, 'rh-amarin/oce-tests')
        self.assertTrue(body['draft'])
        self.assertIn('<!-- oce-run:issue-7-grant-8 -->', body['body'])

    def test_impostor_and_ambiguous_prs_are_rejected(self):
        for field in ('author', 'marker', 'fork'):
            bad = copy.deepcopy(record())
            if field == 'author': bad['user']['id'] = 999
            if field == 'marker': bad['body'] = 'another run'
            if field == 'fork': bad['head']['repo']['full_name'] = 'other/repo'
            api = mock.Mock()
            api.find_open.return_value = [bad]
            with self.subTest(field=field), self.assertRaises(pr.PullRequestError):
                pr.ensure(api, 7, 'issue-7-grant-8', 42)
            api.create.assert_not_called()
        api = mock.Mock()
        api.find_open.return_value = [record(), record()]
        with self.assertRaises(pr.PullRequestError):
            pr.ensure(api, 7, 'issue-7-grant-8', 42)

    def test_unknown_create_is_not_retried(self):
        api = mock.Mock()
        api.find_open.return_value = []
        api.create.side_effect = TimeoutError()
        with self.assertRaises(pr.PullRequestError):
            pr.ensure(api, 7, 'issue-7-grant-8', 42)
        api.create.assert_called_once()


if __name__ == '__main__':
    unittest.main()
