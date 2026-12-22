#!/usr/bin/env python3
import json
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
import oce_candidate
import oce_coordinator as c
import oce_worker_repair as repair
from test_oce_manifest import sample
from test_oce_worker import Store


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        (self.repo / 'keycloak.sh').write_text('protected\n')
        (self.repo / 'knowledge').mkdir()
        (self.repo / 'knowledge/gotchas.md').write_text('known details\n')
        (self.repo / 'scripts').mkdir()
        (self.repo / 'scripts/guard-patch.sh').write_bytes(
            (Path(__file__).resolve().parents[1] / 'scripts/guard-patch.sh').read_bytes())
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        self.manifest = sample()
        self.manifest['source_commit'] = self.base
        self.store = Store()
        def tx(fn, *args):
            c.transact(self.store, fn, *args)
        tx(c.claim, 'run', 'worker')
        tx(c.pin_manifest, 'run', 'worker', 1, self.manifest)
        tx(c.record_gateway, 'run', 'worker', 1, 'SharedGateway123')
        tx(c.reserve_attempt, 'run', 'worker', 1, 'exec', self.base)
        tx(c.finish_attempt, 'run', 'worker', 1, 'exec', 'fail')
        tx(c.cleanup, 'run', 'worker', 1, True, True)
        self.runner = mock.Mock()
        self.runner.gateway_id = 'SharedGateway123'
        self.execution = mock.Mock()
        self.execution.failure_for.return_value = {'failed_step': 'render'}
        self.patch = '--- a/install-oce.sh\n+++ b/install-oce.sh\n@@ -1 +1 @@\n-baseline\n+fixed\n'
        self.runner.run.return_value = {'cause': 'script', 'patch': self.patch}
        self.runner.guard_patch.return_value = True
        self.worker = repair.WorkerRepair(str(self.root), self.store, 'run', 'worker', 1,
                                          self.execution, self.runner)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def test_confirmed_failure_becomes_separate_validated_candidate(self):
        def run(directory):
            inputs = Path(directory) / 'input'
            self.assertEqual((inputs / 'log.txt').read_text(), 'Installer failed at stage: render\n')
            self.assertEqual(set(json.loads((inputs / 'meta.json').read_text())),
                             {'failed_step', 'oce_revision', 'openshell_version', 'openshell_build'})
            self.assertFalse((inputs / 'repo/.git').exists())
            return {'cause': 'script', 'patch': self.patch}
        self.runner.run.side_effect = run
        repo, sha = self.worker.repair(str(self.repo), self.base, self.manifest)
        self.assertNotEqual(sha, self.base)
        self.assertEqual(oce_candidate.validate_candidate(repo, self.base, sha)['candidate_sha'], sha)
        self.assertEqual(self.git('show', 'HEAD:install-oce.sh'), 'baseline')

    def test_ownership_or_untrusted_stage_prevents_agent_run(self):
        self.store.state['owner']['worker_id'] = 'another'
        with self.assertRaises(repair.RepairError):
            self.worker.repair(str(self.repo), self.base, self.manifest)
        self.runner.run.assert_not_called()
        self.store.state['owner']['worker_id'] = 'worker'
        self.execution.failure_for.return_value = {'failed_step': 'private-secret'}
        self.assertIsNone(self.worker.repair(str(self.repo), self.base, self.manifest))
        self.runner.run.assert_not_called()

    def test_rejected_patch_never_becomes_a_candidate(self):
        self.runner.guard_patch.return_value = False
        with self.assertRaises(repair.RepairError):
            self.worker.repair(str(self.repo), self.base, self.manifest)
        self.assertEqual(self.worker.candidates, [])

    def test_non_script_diagnosis_or_other_file_patch_is_not_applied(self):
        self.runner.run.return_value = {'cause': 'upstream', 'patch': ''}
        self.assertIsNone(self.worker.repair(str(self.repo), self.base, self.manifest))
        self.runner.run.return_value = {'cause': 'script', 'patch': self.patch.replace('install-oce.sh', 'keycloak.sh')}
        with self.assertRaises(repair.RepairError):
            self.worker.repair(str(self.repo), self.base, self.manifest)

    def test_real_patch_guard_rejects_tracing_and_accepts_small_fix(self):
        gateway = self.root / 'gateway-real'
        gateway.mkdir(mode=0o700)
        (gateway / 'name').write_text('oce-tests\n')
        (gateway / 'ready').write_text('')
        (gateway / 'gateway.json').write_text(json.dumps({'name': 'oce-tests', 'id': 'SharedGateway123',
                                                        'phase': 'Running', 'status': 'Healthy'}))
        runner = repair.FullsendRunner(str(self.repo), self.base, str(gateway), 'SharedGateway123', 'example-project')
        job = self.root / 'guard-job'
        job.mkdir(mode=0o700)
        self.assertTrue(runner.guard_patch(str(job), self.patch))
        bad = self.patch.replace('+fixed', '+set -x')
        self.assertFalse(runner.guard_patch(str(job), bad))
        self.assertFalse((job / 'candidate.patch').exists())

    def test_fullsend_runner_limits_inherited_environment(self):
        gateway = self.root / 'gateway'
        gateway.mkdir(mode=0o700)
        (gateway / 'name').write_text('oce-tests\n')
        (gateway / 'ready').write_text('')
        (gateway / 'gateway.json').write_text(json.dumps({'name': 'oce-tests', 'id': 'SharedGateway123',
                                                        'phase': 'Running', 'status': 'Healthy'}))
        runner = repair.FullsendRunner(str(self.repo), self.base, str(gateway), 'SharedGateway123', 'example-project')
        def run(args, **kwargs):
            env = kwargs['env']
            self.assertNotIn('ENMAAS_API_KEY', env)
            self.assertNotIn('GH_TOKEN', env)
            self.assertEqual(env['BROKER_SERVICE_ACCOUNT'], 'oce-fixer')
            out = Path(args[-1]) / 'out'
            out.mkdir()
            (out / 'result.json').write_text(json.dumps({'cause': 'script', 'summary': 'x', 'fix': 'y', 'fresh': False}))
            (out / 'patch.diff').write_text(self.patch)
            return SimpleNamespace(returncode=0)
        environment = {'PATH': '/bin', 'HOME': '/tmp', 'ACTIONS_ID_TOKEN_REQUEST_URL': 'url',
                       'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'oidc', 'ENMAAS_API_KEY': 'private', 'GH_TOKEN': 'private'}
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch('oce_worker_repair.subprocess.run', side_effect=run):
            job = self.root / 'job'
            job.mkdir(mode=0o700)
            result = runner.run(str(job))
        self.assertEqual(result, {'cause': 'script', 'patch': self.patch})
        with mock.patch('oce_worker_repair.subprocess.run', return_value=SimpleNamespace(returncode=0)) as guarded:
            self.assertTrue(runner.guard_patch(str(job), self.patch))
            self.assertNotIn('GH_TOKEN', guarded.call_args.kwargs['env'])
            self.assertFalse(runner.guard_patch(str(job), self.patch + '+password=private-value\n'))
            guarded.assert_called_once()
            existing = job / 'candidate.patch'
            existing.write_text('leave intact')
            self.assertFalse(runner.guard_patch(str(job), self.patch))
            self.assertEqual(existing.read_text(), 'leave intact')
            guarded.assert_called_once()


if __name__ == '__main__':
    unittest.main()
