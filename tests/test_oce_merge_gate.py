#!/usr/bin/env python3
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_merge_gate as gate


class MergeGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '--quiet')
        (self.repo / 'install.sh').write_text('baseline\n')
        self.base = self.commit('base')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def index(self, body='{}'):
        (self.repo / 'results').mkdir(exist_ok=True)
        (self.repo / gate.INDEX_PATH).write_text(body + '\n')

    def test_pass_accepts_only_index_changes_after_tested_commit(self):
        (self.repo / 'install.sh').write_text('fixed\n')
        tested = self.commit('fix')
        self.index()
        merged = self.commit('index')
        self.assertEqual(gate.validate_merge_tree(str(self.repo), self.base, merged, tested, 'pass', True, {}), 'verified-pass')
        (self.repo / 'install.sh').write_text('unverified\n')
        changed = self.commit('unverified')
        with self.assertRaises(gate.GateError):
            gate.validate_merge_tree(str(self.repo), self.base, changed, tested, 'pass', True, {})

    def test_failure_result_must_not_include_an_unverified_fix(self):
        self.index()
        result = self.commit('failed result')
        self.assertEqual(gate.validate_merge_tree(str(self.repo), self.base, result, self.base, 'fail', True, {}), 'index-only')
        (self.repo / 'install.sh').write_text('candidate failed\n')
        changed = self.commit('unverified')
        with self.assertRaises(gate.GateError):
            gate.validate_merge_tree(str(self.repo), self.base, changed, self.base, 'fail', True, {})

    def test_index_must_exactly_match_trusted_result(self):
        self.index('{"forged":true}')
        result = self.commit('forged result')
        with self.assertRaises(gate.GateError):
            gate.validate_merge_tree(str(self.repo), self.base, result, self.base, 'fail', True, {})

    def test_evidence_must_be_authenticated_by_the_caller(self):
        self.index()
        result = self.commit('index')
        with self.assertRaises(gate.GateError):
            gate.validate_merge_tree(str(self.repo), self.base, result, self.base, 'pass', False, {})

    def test_changed_merge_base_inputs_invalidate_a_pass(self):
        tested = self.base
        (self.repo / 'other.txt').write_text('new base input\n')
        self.index()
        result = self.commit('result on changed base')
        with self.assertRaises(gate.GateError):
            gate.validate_merge_tree(str(self.repo), self.base, result, tested, 'pass', True, {})

    def test_symlink_index_is_rejected(self):
        (self.repo / 'results').mkdir()
        (self.repo / gate.INDEX_PATH).symlink_to('../install.sh')
        result = self.commit('symlink index')
        with self.assertRaises(gate.GateError):
            gate.validate_merge_tree(str(self.repo), self.base, result, self.base, 'fail', True, {})


if __name__ == '__main__':
    unittest.main()
