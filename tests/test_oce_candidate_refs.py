#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_candidate_refs as refs
import oce_coordinator as c
from test_oce_manifest import sample
from test_oce_worker import Store


class CandidateRefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.remote = self.root / 'remote.git'
        subprocess.run(['git', 'init', '--bare', '-q', str(self.remote)], check=True)
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        (self.repo / 'install-oce.sh').write_text('fixed\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'fix')
        self.sha = self.git('rev-parse', 'HEAD')
        self.manifest = sample()
        self.manifest['source_commit'] = self.base
        self.store = Store()
        for fn, args in ((c.claim, ('run', 'worker')),
                         (c.pin_manifest, ('run', 'worker', 1, self.manifest)),
                         (c.reserve_attempt, ('run', 'worker', 1, 'exec-1', self.base)),
                         (c.finish_attempt, ('run', 'worker', 1, 'exec-1', 'fail')),
                         (c.cleanup, ('run', 'worker', 1, True, True))):
            c.transact(self.store, fn, *args)
        self.adapter = refs.CandidateRefs('/tmp/askpass', lambda _grant: True)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def local_remote(self):
        original = refs._remote
        def local(repo, env, args, *, collect, timeout):
            args = [str(self.remote) if value == refs.REMOTE else value for value in args]
            return original(repo, env, args, collect=collect, timeout=timeout)
        return local

    def test_candidate_is_durable_before_the_next_attempt(self):
        with mock.patch('oce_candidate_refs._remote', side_effect=self.local_remote()):
            self.assertTrue(self.adapter.persist(self.store, 'run', 'worker', 1, str(self.repo), self.sha, self.manifest))
        record = self.store.state['runs']['run']['candidates']['2']
        self.assertEqual(record['state'], 'ready')
        self.assertEqual(subprocess.check_output(['git', '--git-dir', str(self.remote), 'rev-parse',
                                                  'refs/heads/' + record['branch']]).decode().strip(), self.sha)
        c.transact(self.store, c.reserve_attempt, 'run', 'worker', 1, 'exec-2', self.sha)
        self.assertEqual(self.store.state['runs']['run']['attempts'][-1]['candidate_sha'], self.sha)

    def test_existing_candidate_ref_is_never_overwritten(self):
        ref = 'refs/heads/oce-candidate/issue-7-grant-8-attempt-2'
        self.git('push', '-q', str(self.remote), self.base + ':' + ref)
        with mock.patch('oce_candidate_refs._remote', side_effect=self.local_remote()):
            with self.assertRaises(refs.CandidateRefError):
                self.adapter.persist(self.store, 'run', 'worker', 1, str(self.repo), self.sha, self.manifest)
        head = subprocess.check_output(['git', '--git-dir', str(self.remote), 'rev-parse', ref]).decode().strip()
        self.assertEqual(head, self.base)
        self.assertEqual(self.store.state['runs']['run']['candidates']['2']['state'], 'creating')

    def test_unknown_push_retains_lock_and_is_not_blindly_retried(self):
        with mock.patch('oce_candidate_refs._remote', side_effect=[subprocess.TimeoutExpired('git', 1),
                        SimpleNamespace(returncode=0, stdout=b'')]):
            with self.assertRaises(refs.CandidateRefError):
                self.adapter.persist(self.store, 'run', 'worker', 1, str(self.repo), self.sha, self.manifest)
        record = self.store.state['runs']['run']['candidates']['2']
        self.assertEqual(record['state'], 'creating')
        with mock.patch('oce_candidate_refs._remote') as remote:
            with self.assertRaises(refs.CandidateRefError):
                self.adapter.persist(self.store, 'run', 'worker', 1, str(self.repo), self.sha, self.manifest)
            remote.assert_not_called()
        c.transact(self.store, c.interrupt, 'run', 'revoked')
        with mock.patch('oce_candidate_refs._remote', return_value=SimpleNamespace(returncode=0, stdout=b'')):
            with self.assertRaises(refs.CandidateRefError):
                self.adapter.reconcile(self.store, 'run', 'worker', 1, str(self.repo), 2)
        self.assertEqual(self.store.state['runs']['run']['candidates']['2']['state'], 'creating')
        self.assertIsNotNone(self.store.state['owner'])
        head = (self.sha + '\trefs/heads/' + record['branch'] + '\n').encode()
        with mock.patch('oce_candidate_refs._remote', return_value=SimpleNamespace(returncode=0, stdout=head)):
            self.assertFalse(self.adapter.reconcile(self.store, 'run', 'worker', 1, str(self.repo), 2))
        self.assertEqual(self.store.state['runs']['run']['candidates']['2']['state'], 'abandoned')

    def test_wrong_owner_or_secret_shaped_patch_never_pushes(self):
        with mock.patch('oce_candidate_refs._remote') as remote:
            with self.assertRaises(refs.CandidateRefError):
                self.adapter.persist(self.store, 'run', 'stale', 1, str(self.repo), self.sha, self.manifest)
            remote.assert_not_called()
        (self.repo / 'install-oce.sh').write_text('password=private-value\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'unsafe')
        unsafe = self.git('rev-parse', 'HEAD')
        with mock.patch('oce_candidate_refs._remote') as remote:
            with self.assertRaises(refs.CandidateRefError):
                self.adapter.persist(self.store, 'run', 'worker', 1, str(self.repo), unsafe, self.manifest)
            remote.assert_not_called()


if __name__ == '__main__':
    unittest.main()
