#!/usr/bin/env python3
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_oce_manifest import sample as sample_manifest
import oce_ref_store as storage
import oce_coordinator as coordinator


class RefStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.remote = str(base / 'remote.git')
        self.source = base / 'source'
        self.source.mkdir()
        subprocess.run(['git', 'init', '--bare', '--quiet', self.remote], check=True)
        subprocess.run(['git', 'init', '--quiet'], cwd=self.source, check=True)
        (self.source / 'journal.json').write_text('{"runs":{}}\n')
        subprocess.run(['git', 'add', 'journal.json'], cwd=self.source, check=True)
        env = os.environ.copy()
        env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                    'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        subprocess.run(['git', 'commit', '-qm', 'init'], cwd=self.source, env=env, check=True)
        subprocess.run(['git', 'push', '-q', self.remote, 'HEAD:' + storage.REF], cwd=self.source, check=True)
        self.a = storage.RefStore(self.remote)
        self.b = storage.RefStore(self.remote)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)

    def test_persists_across_independent_stores(self):
        base, value = self.a.read()
        value['runs']['one'] = {'attempts': 1}
        new = self.a.publish(base, value)
        read_sha, read_value = self.b.read()
        self.assertEqual(read_sha, new)
        self.assertEqual(read_value['runs']['one']['attempts'], 1)

    def test_concurrent_sibling_commit_is_not_accepted(self):
        first, one = self.a.read()
        second, two = self.b.read()
        self.assertEqual(first, second)
        one['runs']['one'] = 1
        two['runs']['two'] = 2
        self.a.publish(first, one)
        with self.assertRaises(storage.StoreError):
            self.b.publish(second, two)
        _, current = self.b.read()
        self.assertEqual(current, {'runs': {'one': 1}})
        current['runs']['two'] = 2
        self.b.publish(self.b.read()[0], current)
        self.assertEqual(self.a.read()[1], {'runs': {'one': 1, 'two': 2}})

    def test_deleted_branch_cannot_be_recreated_by_stale_writer(self):
        base, state = self.a.read()
        subprocess.run(['git', '--git-dir=' + self.remote, 'update-ref', '-d', storage.REF], check=True)
        with self.assertRaises(storage.StoreError):
            self.a.publish(base, state)

    def test_coordination_transitions_persist_across_independent_stores(self):
        base, _ = self.a.read()
        self.a.publish(base, coordinator.initial_state())
        grant = {'repository_id': 1, 'issue_id': 1, 'issue_number': 1, 'grant_id': 4,
                 'actor_id': 3, 'request_sha256': 'x', 'request': {'oce_channel': 'latest'}}
        coordinator.transact(self.a, coordinator.accept, 'run', grant)
        coordinator.transact(self.b, coordinator.claim, 'run', 'worker')
        coordinator.transact(self.b, coordinator.pin_manifest, 'run', 'worker', 1, sample_manifest())
        coordinator.transact(self.a, coordinator.reserve_attempt, 'run', 'worker', 1, 'exec-1', 'candidate')
        _, current = self.b.read()
        self.assertEqual(current['runs']['run']['attempts'][0]['execution_id'], 'exec-1')
        self.assertEqual(current['runs']['run']['state'], 'testing')

    def test_credentials_in_remote_are_refused(self):
        with self.assertRaises(storage.StoreError):
            storage.RefStore('https://user:secret@example.com/repo')

    def test_non_object_and_oversized_state_are_refused(self):
        base, _ = self.a.read()
        for value in (['not an object'], {'large': 'x' * (storage.MAX_BYTES + 1)}):
            with self.subTest(value_type=type(value)), self.assertRaises(storage.StoreError):
                self.a.publish(base, value)
        self.assertEqual(self.a.read()[0], base)


if __name__ == '__main__':
    unittest.main()
