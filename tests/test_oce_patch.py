#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_patch


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        (self.repo / 'verifier.py').write_text('trusted\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def diff(self):
        return subprocess.check_output(['git', 'diff'], cwd=self.repo, env=self.env).decode()

    def test_patch_creates_isolated_commit_without_executing_code(self):
        (self.repo / 'install-oce.sh').write_text('touch SHOULD_NOT_EXIST\n')
        patch = self.diff()
        self.git('checkout', '--', 'install-oce.sh')
        dest = self.root / 'candidate'
        identity = oce_patch.prepare(str(self.repo), self.base, {'cause': 'script', 'patch': patch}, str(dest))
        self.assertNotEqual(identity['candidate_sha'], self.base)
        self.assertFalse((dest / 'SHOULD_NOT_EXIST').exists())
        content = subprocess.check_output(['git', '-C', str(dest), 'show', identity['candidate_sha'] + ':install-oce.sh']).decode()
        self.assertEqual(content, 'touch SHOULD_NOT_EXIST\n')
        self.assertEqual((self.repo / 'install-oce.sh').read_text(), 'baseline\n')

    def test_changes_to_verifier_are_rejected_and_destination_removed(self):
        (self.repo / 'install-oce.sh').write_text('repair\n')
        (self.repo / 'verifier.py').write_text('fake pass\n')
        patch = self.diff()
        dest = self.root / 'candidate'
        with self.assertRaises(oce_patch.PatchError):
            oce_patch.prepare(str(self.repo), self.base, {'cause': 'script', 'patch': patch}, str(dest))
        self.assertFalse(dest.exists())

    def test_non_script_and_empty_patches_are_rejected(self):
        for result in ({'cause': 'upstream', 'patch': 'bad'}, {'cause': 'script', 'patch': ''}):
            with self.subTest(result=result), self.assertRaises(oce_patch.PatchError):
                oce_patch.prepare(str(self.repo), self.base, result, str(self.root / 'candidate'))


if __name__ == '__main__':
    unittest.main()
