#!/usr/bin/env python3
"""Exercise the candidate boundary without a gateway or cluster."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ExecutionBoundaryTests(unittest.TestCase):
    def test_candidate_is_materialized_but_never_launched_with_cluster_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            repo, work, tools = root / 'repo', root / 'work', root / 'bin'
            (repo / 'scripts').mkdir(parents=True)
            tools.mkdir()
            shutil.copyfile(ROOT / 'scripts/install-fullsend.sh', repo / 'scripts/install-fullsend.sh')
            shutil.copyfile(ROOT / 'scripts/oce_candidate.py', repo / 'scripts/oce_candidate.py')
            (repo / 'install-oce.sh').write_text('#!/bin/sh\necho baseline\n')
            marker = root / 'kubectl-called'
            kubectl = tools / 'kubectl'
            kubectl.write_text('#!/bin/sh\ntouch "$BOUNDARY_MARKER"\nexit 0\n')
            kubectl.chmod(0o755)
            env = os.environ.copy()
            env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                        'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=repo, env=env).decode().strip()
            git('init', '-q')
            git('add', '-A')
            git('commit', '-qm', 'base')
            base = git('rev-parse', 'HEAD')
            (repo / 'install-oce.sh').write_text('#!/bin/sh\necho candidate\n')
            git('add', 'install-oce.sh')
            git('commit', '-qm', 'candidate')
            candidate = git('rev-parse', 'HEAD')
            git('checkout', '-q', '--detach', base)
            env.update({'PATH': str(tools) + os.pathsep + env['PATH'], 'BOUNDARY_MARKER': str(marker),
                        'ISSUE': '1', 'WORK_DIR': str(work), 'OCE_GW_DIR': str(root / 'gateway'),
                        'OCE_TEST_API_URL': 'https://c111-e.us-east.containers.cloud.ibm.com:31195',
                        'KUBECONFIG': str(root / 'kubeconfig'), 'SA_FILE': str(root / 'sa'),
                        'ENMAAS_API_KEY_FILE': str(root / 'key'), 'OCE_CANDIDATE_SHA': candidate,
                        'OCE_PROTECTED_SHA': base})
            proc = subprocess.run(['bash', str(repo / 'scripts/install-fullsend.sh')],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b'deterministic protected executor', proc.stderr)
            self.assertEqual((work / 'candidate/install-oce.sh').read_text(), '#!/bin/sh\necho candidate\n')
            self.assertFalse(marker.exists(), 'kubectl ran before the candidate execution guard')


if __name__ == '__main__':
    unittest.main()
