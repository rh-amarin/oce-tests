#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_manifest
import oce_merge_gate
import oce_publish
from test_oce_manifest import sample


class PublicationTests(unittest.TestCase):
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
        self.git('add', '-A')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        (self.repo / 'install-oce.sh').write_text('fixed\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'candidate')
        self.candidate = self.git('rev-parse', 'HEAD')
        self.manifest = sample()
        self.manifest['source_commit'] = self.base
        self.manifest_sha = oce_manifest.identity(self.manifest)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def journal(self, passed):
        attempts = [{'ordinal': 1, 'candidate_sha': self.base, 'status': 'fail'},
                    {'ordinal': 2, 'candidate_sha': self.candidate, 'status': 'pass' if passed else 'fail'}]
        if passed:
            attempts[-1]['evidence'] = {'candidate_sha': self.candidate, 'manifest_sha256': self.manifest_sha,
                'agent_run_id': 'turn', 'challenge_sha256': 'e' * 64,
                'agent_id': 'agent-123', 'namespace_id': 'namespace-123',
                'runtime_image_id': 'sha256:' + 'a' * 64, 'runtime_pod_uid': 'PodUID123',
                'runtime_sandbox_id': 'Sandbox123', 'runtime_namespace': 'openshell-0123456789abcdef-oce-tenant',
                'controller_image': self.manifest['controller_image'], 'runtime_image': self.manifest['runtime_image'],
                'openshell_version': self.manifest['openshell_version'], 'openshell_build': self.manifest['openshell_build']}
        return {'version': 1, 'owner': None, 'runs': {'run': {'state': 'publishing', 'sequence': 1,
                'grant': {'issue_number': 7}, 'manifest': {'inputs': self.manifest, 'sha256': self.manifest_sha},
                'attempts': attempts}}}

    def test_passing_repair_is_parent_of_result_commit(self):
        dest = self.root / 'publication'
        result = oce_publish.prepare(str(self.repo), self.base, self.journal(True), 'run',
                                     'rh-amarin/oce-tests', 8, str(dest))
        self.assertEqual(result['source_sha'], self.candidate)
        self.assertEqual(result['outcome'], 'pass')
        self.assertEqual(oce_merge_gate.validate_merge_tree(str(dest), self.base, result['result_sha'],
                         self.candidate, 'pass', True, result['index']), 'verified-pass')

    def test_preparation_failure_creates_index_only_inconclusive_commit(self):
        dest = self.root / 'publication'
        journal = {'version': 1, 'owner': None, 'runs': {'run': {'state': 'publishing', 'sequence': 1,
                   'grant': {'issue_number': 7}, 'manifest': None, 'attempts': []}}}
        result = oce_publish.prepare(str(self.repo), self.base, journal, 'run',
                                     'rh-amarin/oce-tests', 8, str(dest))
        self.assertEqual(result['outcome'], 'inconclusive')
        self.assertEqual(result['index']['unresolved']['7']['outcome'], 'inconclusive')
        self.assertEqual(oce_merge_gate.validate_merge_tree(str(dest), self.base, result['result_sha'],
                         self.base, 'inconclusive', True, result['index']), 'index-only')

    def test_failed_candidate_is_absent_from_publication_branch(self):
        dest = self.root / 'publication'
        result = oce_publish.prepare(str(self.repo), self.base, self.journal(False), 'run',
                                     'rh-amarin/oce-tests', 8, str(dest))
        self.assertEqual(result['source_sha'], self.base)
        paths = subprocess.check_output(['git', '-C', str(dest), 'diff', '--name-only', self.base,
                                         result['result_sha']]).decode().splitlines()
        self.assertEqual(paths, ['results/latest.json'])
        self.assertEqual(oce_merge_gate.validate_merge_tree(str(dest), self.base, result['result_sha'],
                         self.base, 'fail', True, result['index']), 'index-only')


if __name__ == '__main__':
    unittest.main()
