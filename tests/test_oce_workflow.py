#!/usr/bin/env python3
import concurrent.futures
import copy
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_journal as journal
import oce_request as request


def fixture():
    issue = {'id': 42, 'number': 7, 'state': 'open', 'updated_at': '2026-12-22T10:00:00Z',
             'body': '### OCE image channel\n\n_No response_\n', 'labels': [{'name': request.LABEL}]}
    actor = {'id': 9, 'login': 'alice', 'type': 'User'}
    snapshot = {'action': 'labeled', 'label': {'name': request.LABEL}, 'issue': copy.deepcopy(issue),
                'repository': {'id': 5}, 'sender': actor}
    events = [{'id': 99, 'event': 'labeled', 'label': {'name': request.LABEL}, 'actor': actor,
               'created_at': issue['updated_at']}]
    permission = {'user': {'id': 9, 'permissions': {'push': True}}}
    return snapshot, issue, events, permission


class RequestTests(unittest.TestCase):
    def test_blank_version_is_latest_and_matches_case_insensitive_placeholder(self):
        data = request.authorize(*fixture())
        self.assertEqual(data['request'], {'oce_channel': 'latest'})
        self.assertEqual(data['grant_id'], 99)
        self.assertEqual(len(data['request_sha256']), 64)

    def test_material_edit_requires_new_grant(self):
        snapshot, current, events, permission = fixture()
        current['body'] = '### OCE image channel\n\nstable\n'
        with self.assertRaises(request.InvalidRequest):
            request.authorize(snapshot, current, events, permission)

    def test_revoked_or_replaced_grant_is_rejected(self):
        snapshot, current, events, permission = fixture()
        events.append({'id': 100, 'event': 'unlabeled', 'label': {'name': request.LABEL}})
        with self.assertRaises(request.InvalidRequest):
            request.authorize(snapshot, current, events, permission)

    def test_permission_response_must_belong_to_granting_actor(self):
        snapshot, current, events, permission = fixture()
        permission['user']['id'] = 999
        with self.assertRaises(request.InvalidRequest):
            request.authorize(snapshot, current, events, permission)

    def test_live_grant_revalidation_detects_revocation_edits_and_permission_loss(self):
        snapshot, current, events, permission = fixture()
        grant = request.authorize(snapshot, current, events, permission)
        self.assertTrue(request.revalidate(grant, current, events, permission, 5))
        modified = copy.deepcopy(current)
        modified['body'] = '### OCE image channel\n\nstable'
        with self.assertRaises(request.InvalidRequest):
            request.revalidate(grant, modified, events, permission, 5)
        revoked = events + [{'id': 100, 'event': 'unlabeled', 'label': {'name': request.LABEL}}]
        with self.assertRaises(request.InvalidRequest):
            request.revalidate(grant, current, revoked, permission, 5)
        lost = {'user': {'id': 9, 'permissions': {'push': False}}}
        with self.assertRaises(request.InvalidRequest):
            request.revalidate(grant, current, events, lost, 5)

    def test_duplicate_grants_in_same_second_are_ambiguous(self):
        snapshot, current, events, permission = fixture()
        events.append(dict(events[0], id=100))
        with self.assertRaises(request.InvalidRequest):
            request.authorize(snapshot, current, events, permission)

    def test_duplicate_heading_or_legacy_override_fails_closed(self):
        for body in ('### OCE image channel\na\n### OCE image channel\nb',
                     '### OCE image channel\nlatest\n### Keep the install\nyes',
                     '### OCE image channel\nlatest\n### OCE commit\nabcdef0'):
            with self.subTest(body=body), self.assertRaises(request.InvalidRequest):
                request.normalize(body)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(pathlib.Path(self.tmp.name) / 'journal.sqlite')
        self.db = journal.connect(self.path)
        self.addCleanup(self.db.close)
        self.grant = request.authorize(*fixture())
        journal.accept(self.db, 'run-1', self.grant)

    def test_duplicate_issue_and_grant_cannot_be_accepted(self):
        with self.assertRaises(journal.JournalError):
            journal.accept(self.db, 'run-2', self.grant)

    def test_reservation_is_atomic_and_budget_never_refunds(self):
        for index in range(1, 4):
            journal.transition(self.db, 'run-1', 'queued' if index == 1 else 'repairing', 'preparing')
            self.assertEqual(journal.reserve_attempt(self.db, 'run-1', f'exec-{index}', 'source-sha'), index)
            journal.transition(self.db, 'run-1', 'testing', 'cleaning')
            journal.transition(self.db, 'run-1', 'cleaning', 'diagnosing')
            journal.transition(self.db, 'run-1', 'diagnosing', 'repairing')
        journal.transition(self.db, 'run-1', 'repairing', 'preparing')
        with self.assertRaises(journal.JournalError):
            journal.reserve_attempt(self.db, 'run-1', 'exec-4', 'source-sha')
        self.assertEqual(self.db.execute('SELECT attempts FROM runs').fetchone()[0], 3)

    def test_preparing_must_cleanup_before_cancellation(self):
        journal.transition(self.db, 'run-1', 'queued', 'preparing')
        with self.assertRaises(journal.JournalError):
            journal.transition(self.db, 'run-1', 'preparing', 'cancelled')
        journal.transition(self.db, 'run-1', 'preparing', 'cleaning')
        journal.transition(self.db, 'run-1', 'cleaning', 'cancelled')

    def test_testing_cannot_be_entered_without_reservation(self):
        journal.transition(self.db, 'run-1', 'queued', 'preparing')
        with self.assertRaises(journal.JournalError):
            journal.transition(self.db, 'run-1', 'preparing', 'testing')

    def test_competing_workers_cannot_both_reserve(self):
        journal.transition(self.db, 'run-1', 'queued', 'preparing')
        def reserve(number):
            db = journal.connect(self.path)
            try:
                return journal.reserve_attempt(db, 'run-1', f'worker-{number}', 'source-sha')
            except journal.JournalError:
                return None
            finally:
                db.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(reserve, (1, 2)))
        self.assertEqual(sorted(x for x in result if x is not None), [1])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
