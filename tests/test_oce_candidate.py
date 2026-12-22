#!/usr/bin/env python3
import hashlib
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_candidate as candidate


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        (self.repo / 'verifier.py').write_text('trusted\n')
        self.base = self.commit('base')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def test_installer_only_candidate_is_accepted(self):
        (self.repo / 'install-oce.sh').write_text('fix\n')
        sha = self.commit('fix')
        result = candidate.validate_candidate(str(self.repo), self.base, sha)
        self.assertEqual(result['candidate_sha'], sha)
        self.assertEqual(result['installer_blob'], self.git('rev-parse', sha + ':install-oce.sh'))
        self.assertEqual(result['installer_sha256'], hashlib.sha256(b'fix\n').hexdigest())

    def test_materializes_verified_commit_without_running_candidate(self):
        (self.repo / 'install-oce.sh').write_text('touch SHOULD_NOT_EXIST\n')
        sha = self.commit('fix')
        dest = self.repo.parent / (self.repo.name + '-candidate')
        self.addCleanup(lambda: __import__('shutil').rmtree(dest, ignore_errors=True))
        result = candidate.materialize_candidate(str(self.repo), self.base, sha, str(dest))
        self.assertEqual(result['candidate_sha'], sha)
        self.assertEqual((dest / 'install-oce.sh').read_text(), 'touch SHOULD_NOT_EXIST\n')
        self.assertFalse((dest / 'SHOULD_NOT_EXIST').exists())
        with self.assertRaises(candidate.CandidateError):
            candidate.materialize_candidate(str(self.repo), self.base, sha, str(dest))

    def test_materializes_immutable_baseline_without_treating_it_as_a_fix(self):
        dest = self.repo.parent / (self.repo.name + '-baseline')
        self.addCleanup(lambda: __import__('shutil').rmtree(dest, ignore_errors=True))
        result = candidate.materialize_candidate(str(self.repo), self.base, self.base, str(dest))
        self.assertEqual(result['installer_sha256'], hashlib.sha256(b'baseline\n').hexdigest())
        self.assertEqual((dest / 'install-oce.sh').read_text(), 'baseline\n')
        with self.assertRaises(candidate.CandidateError):
            candidate.validate_candidate(str(self.repo), self.base, self.base)

    def test_materializes_candidate_not_on_a_local_branch(self):
        (self.repo / 'install-oce.sh').write_text('candidate\n')
        sha = self.commit('candidate')
        self.git('reset', '--hard', self.base)
        dest = self.repo.parent / (self.repo.name + '-unreferenced')
        self.addCleanup(lambda: __import__('shutil').rmtree(dest, ignore_errors=True))
        candidate.materialize_candidate(str(self.repo), self.base, sha, str(dest))
        self.assertEqual((dest / 'install-oce.sh').read_text(), 'candidate\n')

    def test_verifier_or_workflow_changes_are_rejected(self):
        (self.repo / 'install-oce.sh').write_text('fix\n')
        (self.repo / 'verifier.py').write_text('fake pass\n')
        sha = self.commit('bad')
        with self.assertRaises(candidate.CandidateError):
            candidate.validate_candidate(str(self.repo), self.base, sha)

    def test_symlink_and_mode_changes_are_rejected(self):
        (self.repo / 'install-oce.sh').unlink()
        (self.repo / 'install-oce.sh').symlink_to('verifier.py')
        sha = self.commit('symlink')
        with self.assertRaises(candidate.CandidateError):
            candidate.validate_candidate(str(self.repo), self.base, sha)

    def test_unchanged_source_is_not_a_candidate(self):
        with self.assertRaises(candidate.CandidateError):
            candidate.validate_candidate(str(self.repo), self.base, self.base)

    def test_non_descendant_candidate_is_rejected(self):
        self.git('checkout', '--orphan', 'unrelated', '-q')
        (self.repo / 'install-oce.sh').write_text('unrelated\n')
        sha = self.commit('other')
        with self.assertRaises(candidate.CandidateError):
            candidate.validate_candidate(str(self.repo), self.base, sha)


if __name__ == '__main__':
    unittest.main()
