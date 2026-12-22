#!/usr/bin/env python3
"""Local component integration; no real OCE, GitHub or HyperShell calls."""
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_oce_manifest import sample as sample_manifest
import oce_candidate as candidate
import oce_coordinator as coordinator
import oce_gateway as gateway
import oce_index as index
import oce_executor as executor
import oce_merge_gate as gate
import oce_patch
import oce_ref_store as storage
import oce_verifier as verifier


class PipelineComponentsTest(unittest.TestCase):
    def test_baseline_failure_repair_retest_and_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            remote = root / 'journal.git'
            repo = root / 'repo'
            repo.mkdir()
            env = os.environ.copy()
            env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                        'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=repo, env=env).decode().strip()
            subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
            git('init', '-q')
            (repo / 'journal.json').write_text('{}\n')
            git('add', 'journal.json')
            git('commit', '-qm', 'journal')
            git('push', '-q', str(remote), 'HEAD:' + storage.REF)
            (repo / 'journal.json').unlink()
            (repo / 'install-oce.sh').write_text('baseline\n')
            (repo / 'scripts').mkdir()
            (repo / 'scripts/sandbox-install.sh').write_text('#!/bin/sh\nexit 0\n')
            git('add', '-A')
            git('commit', '-qm', 'baseline')
            baseline = git('rev-parse', 'HEAD')
            journal = storage.RefStore(str(remote))
            self.addCleanup(journal.close)
            root_sha, _ = journal.read()
            journal.publish(root_sha, coordinator.initial_state())
            grant = {'repository_id': 1, 'issue_id': 2, 'issue_number': 2, 'grant_id': 3,
                     'actor_id': 4, 'request_sha256': 'x', 'request': {'oce_channel': 'latest'}}
            def tx(operation, *args, **kwargs):
                return coordinator.transact(journal, operation, *args, **kwargs)[1]
            tx(coordinator.accept, 'run', grant)
            tx(coordinator.claim, 'run', 'worker')
            manifest = sample_manifest()
            manifest['sandbox_image'] = executor.SANDBOX_IMAGE
            manifest['source_commit'] = baseline
            manifest['policy_sha256'] = hashlib.sha256(b'version: 1').hexdigest()
            manifest['scenario_sha256'] = hashlib.sha256(b'#!/bin/sh\nexit 0\n').hexdigest()
            tx(coordinator.pin_manifest, 'run', 'worker', 1, manifest)
            tx(coordinator.reserve_gateway_creation, 'run', 'worker', 1)
            client = mock.Mock()
            client.list_by_name.side_effect = [[], [{'name': 'oce-tests', 'id': 'gw-1', 'owner': 'owner',
                                                      'placement': 'cluster', 'ready': True}]]
            client.create_once.return_value = 'gw-1'
            selected = gateway.ensure(client, 'owner', 'cluster', creation_reserved=True, global_visibility_verified=True)
            tx(coordinator.record_gateway, 'run', 'worker', 1, selected['id'])
            tx(coordinator.reserve_attempt, 'run', 'worker', 1, 'attempt-1', baseline)
            tx(coordinator.finish_attempt, 'run', 'worker', 1, 'attempt-1', 'fail')
            tx(coordinator.cleanup, 'run', 'worker', 1, True, retry=True)
            (repo / 'install-oce.sh').write_text('repaired\n')
            patch = git('diff') + '\n'
            git('checkout', '--', 'install-oce.sh')
            patch_repo = root / 'patch-repo'
            candidate_record = oce_patch.prepare(str(repo), baseline, {'cause': 'script', 'patch': patch}, str(patch_repo))
            tested = candidate_record['candidate_sha']
            git('fetch', '-q', str(patch_repo), tested)
            git('checkout', '-q', '--detach', tested)
            tx(coordinator.reserve_candidate, 'run', 'worker', 1, tested)
            _, current = journal.read()
            branch = current['runs']['run']['candidates']['2']['branch']
            tx(coordinator.record_candidate, 'run', 'worker', 1, 2, branch, tested)
            tx(coordinator.reserve_attempt, 'run', 'worker', 1, 'attempt-2', tested)
            isolated = root / 'isolated'
            candidate.materialize_candidate(str(patch_repo), baseline, tested, str(isolated))
            inputs = root / 'inputs'
            inputs.mkdir()
            (inputs / 'gateway.json').write_text('{}')
            (inputs / 'oidc.json').write_text('{}')
            (inputs / 'callback-ca.pem').write_text('public certificate')
            policy = root / 'policy.yaml'
            policy.write_text('version: 1')
            pin = 'example.invalid/image@sha256:' + 'a' * 64
            env_vars = {'OCE_PREFIX': 'fs2', 'OCE_GATEWAY_IP': '10.0.0.1', 'OCE_CHANNEL': 'latest',
                        'OCE_CONTROLLER_IMAGE': pin, 'OCE_RUNTIME_IMAGE': pin,
                        'ENVOY_IMAGE': pin, 'POSTGRES_IMAGE': pin}
            sandbox = mock.Mock()
            sandbox.list_names.return_value = set()
            sandbox.exec.return_value = 0
            execution = executor.run_attempt(sandbox, gateway='disposable-gateway', name='oce-attempt-2',
                                             candidate=isolated, installer_sha256=candidate_record['installer_sha256'],
                                             manifest=manifest, inputs=inputs, policy=policy, environment=env_vars)
            self.assertEqual(execution['result'], 'installer_completed')
            sandbox.delete.assert_called_once()
            def send(_namespace, _agent, prompt):
                return {'runId': 'turn-2', 'outcome': {'status': 'ok',
                        'terminalReply': {'text': prompt.split()[-1]}}}
            evidence = verifier.verify_agent_turn('namespace', 'agent', send)
            self.assertEqual(evidence['result'], 'pass')
            proof = {'candidate_sha': tested, 'manifest_sha256': execution['manifest_sha256'],
                     'agent_run_id': evidence['run_id'], 'challenge_sha256': evidence['challenge_sha256'],
                     'agent_id': 'agent', 'namespace_id': 'namespace',
                     'runtime_image_id': 'sha256:' + 'a' * 64, 'runtime_pod_uid': 'PodUID123',
                     'runtime_sandbox_id': 'Sandbox123', 'runtime_namespace': 'openshell-0123456789abcdef-oce-tenant',
                     'controller_image': manifest['controller_image'], 'runtime_image': manifest['runtime_image'],
                     'openshell_version': manifest['openshell_version'], 'openshell_build': manifest['openshell_build']}
            tx(coordinator.finish_attempt, 'run', 'worker', 1, 'attempt-2', 'pass', proof)
            state = tx(coordinator.cleanup, 'run', 'worker', 1, True)
            self.assertEqual([x['status'] for x in state['runs']['run']['attempts']], ['fail', 'pass'])
            (repo / 'results').mkdir()
            published = index.update_from_journal({'version': 1, 'pairs': {}}, state, 'run',
                                                  repository='rh-amarin/oce-tests', action_run=9)
            (repo / gate.INDEX_PATH).write_text(json.dumps(published, sort_keys=True, separators=(',', ':')) + '\n')
            git('add', gate.INDEX_PATH)
            git('commit', '-qm', 'result')
            final = git('rev-parse', 'HEAD')
            self.assertEqual(gate.validate_merge_tree(str(repo), baseline, final, tested, 'pass', True, published), 'verified-pass')


if __name__ == '__main__':
    unittest.main()
