#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_pending


class PendingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        Path(self.repo, 'install-oce.sh').write_text('baseline\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', self.repo, *args], env=self.env).decode().strip()

    def test_only_pending_file_is_added_without_changing_checkout(self):
        result = oce_pending.prepare(self.repo, self.base, 'run-7', 7)
        self.assertEqual(self.git('diff', '--name-only', self.base, result['commit']), result['path'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertIn('"state":"pending"', self.git('show', result['commit'] + ':' + result['path']))

    def test_rejects_bad_issue_or_run_and_existing_pending_path(self):
        for run, issue in [('x/../y', 7), ('run', True), ('run', 0)]:
            with self.assertRaises(oce_pending.PendingError):
                oce_pending.prepare(self.repo, self.base, run, issue)
        result = oce_pending.prepare(self.repo, self.base, 'run', 7)
        with self.assertRaises(oce_pending.PendingError):
            oce_pending.prepare(self.repo, result['commit'], 'another', 7)


if __name__ == '__main__':
    unittest.main()
