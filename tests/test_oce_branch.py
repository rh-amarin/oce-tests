#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_branch


class BranchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.remote = str(self.root / 'remote.git')
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        subprocess.run(['git', 'init', '--bare', '-q', self.remote], check=True)
        self.git('init', '-q')
        (self.repo / 'file').write_text('one')
        self.git('add', '-A')
        self.git('commit', '-qm', 'one')
        self.first = self.git('rev-parse', 'HEAD')
        (self.repo / 'file').write_text('two')
        self.git('commit', '-qam', 'two')
        self.second = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def test_create_and_update_require_exact_previous_head(self):
        ref = oce_branch.push(str(self.repo), self.remote, 7, self.first, None)
        self.assertEqual(ref, 'refs/heads/oce-agent/issue-7')
        with self.assertRaises(oce_branch.BranchError):
            oce_branch.push(str(self.repo), self.remote, 7, self.second, None)
        oce_branch.push(str(self.repo), self.remote, 7, self.second, self.first)
        with self.assertRaises(oce_branch.BranchError):
            oce_branch.push(str(self.repo), self.remote, 7, self.first, self.first)
        current = subprocess.check_output(['git', '--git-dir=' + self.remote, 'rev-parse', ref]).decode().strip()
        self.assertEqual(current, self.second)

    def test_invalid_branch_and_credential_url_are_rejected(self):
        with self.assertRaises(oce_branch.BranchError):
            oce_branch.push(str(self.repo), self.remote, -1, self.first, None)
        with self.assertRaises(oce_branch.BranchError):
            oce_branch.push(str(self.repo), 'https://x:secret@example.com/repo', 7, self.first, None)


if __name__ == '__main__':
    unittest.main()
