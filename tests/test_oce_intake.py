#!/usr/bin/env python3
import copy
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_intake as intake
import oce_request


def fixture():
    issue = {'id': 42, 'number': 7, 'state': 'open', 'updated_at': '2026-12-22T10:00:00Z',
             'body': '### OCE image channel\n\n_No response_\n', 'labels': [{'name': oce_request.LABEL}]}
    actor = {'id': 9, 'login': 'alice', 'type': 'User'}
    snapshot = {'action': 'labeled', 'label': {'name': oce_request.LABEL}, 'issue': copy.deepcopy(issue),
                'repository': {'id': 5, 'full_name': 'owner/repo'}, 'sender': actor}
    event = {'id': 99, 'event': 'labeled', 'label': {'name': oce_request.LABEL}, 'actor': actor,
             'created_at': issue['updated_at']}
    permission = {'user': {'id': 9, 'permissions': {'push': True}}}
    return snapshot, [issue, [event], permission]


class IntakeTests(unittest.TestCase):
    def test_reads_live_issue_history_and_actor_permission(self):
        snapshot, responses = fixture()
        read = mock.Mock(side_effect=responses)
        result = intake.inspect(snapshot, 'owner/repo', read)
        self.assertEqual(result['grant_id'], 99)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(result['request'], {'oce_channel': 'latest'})

    def test_rejects_mismatched_repo_before_any_api_call(self):
        snapshot, _ = fixture()
        read = mock.Mock()
        with self.assertRaises(intake.IntakeError):
            intake.inspect(snapshot, 'other/repo', read)
        read.assert_not_called()

    def test_rejects_live_request_changes(self):
        snapshot, responses = fixture()
        responses[0]['body'] = '### OCE image channel\n\nstable'
        with self.assertRaises(intake.IntakeError):
            intake.inspect(snapshot, 'owner/repo', mock.Mock(side_effect=responses))

    def test_rejects_invalid_login_before_building_api_path(self):
        snapshot, _ = fixture()
        snapshot['sender']['login'] = '../other'
        with self.assertRaises(intake.IntakeError):
            intake.inspect(snapshot, 'owner/repo', mock.Mock())

    def test_revalidation_fetches_current_repository_issue_and_granting_actor(self):
        snapshot, responses = fixture()
        grant = intake.inspect(snapshot, 'owner/repo', mock.Mock(side_effect=responses))
        issue, events, permission = responses
        read = mock.Mock(side_effect=[{'id': 5}, issue, events, permission])
        self.assertTrue(intake.revalidate(grant, 'owner/repo', read))
        self.assertEqual(read.call_count, 4)

    def test_revalidation_rejects_replaced_repository(self):
        snapshot, responses = fixture()
        grant = intake.inspect(snapshot, 'owner/repo', mock.Mock(side_effect=responses))
        issue, events, permission = responses
        read = mock.Mock(side_effect=[{'id': 999}, issue, events, permission])
        with self.assertRaises(intake.IntakeError):
            intake.revalidate(grant, 'owner/repo', read)

    @mock.patch('oce_intake.subprocess.run')
    def test_paginates_issue_events(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = b'[[{"id":1}],[{"id":2}]]'
        self.assertEqual(intake.github('repos/owner/repo/issues/1/events'), [{'id': 1}, {'id': 2}])


if __name__ == '__main__':
    unittest.main()
