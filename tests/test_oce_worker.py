#!/usr/bin/env python3
import copy
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator as c
import oce_manifest
import oce_worker
import oce_worker_credentials
import oce_worker_repair
import oce_relay_kube
import oce_resolver
import oce_test_gateway
import oce_gateway
from test_oce_manifest import sample


class Store:
    def __init__(self):
        grant = {'repository_id': 1, 'issue_id': 7, 'issue_number': 7, 'grant_id': 8,
                 'actor_id': 9, 'request_sha256': 'x', 'request': {'oce_channel': 'latest'}}
        self.state = c.accept(c.initial_state(), 'run', grant)
        self.version = 0
    def read(self):
        return self.version, copy.deepcopy(self.state)
    def publish(self, parent, state):
        if parent != self.version:
            raise RuntimeError('conflict')
        self.version += 1
        self.state = copy.deepcopy(state)
        return self.version


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        self.manifest = sample()
        self.manifest['source_commit'] = self.base
        self.manifest['openshell_gateway_id'] = 'TestGateway12345'
        self.store = Store()
        self.adapters = mock.Mock()
        self.adapters.authorized.return_value = True
        self.adapters.ensure_pr.return_value = {'number': 11, 'branch': 'oce-agent/issue-7'}
        self.adapters.resolve.side_effect = self.resolve_manifest
        self.adapters.gateway_end.side_effect = self.end_gateway
        self.adapters.cleanup.return_value = True
        self.adapters.execute.return_value = 'completed'
        self.adapters.failure_for.return_value = {'failed_step': 'render'}
        self.adapters.persist_candidate.side_effect = self.persist_candidate
        self.adapters.verify.side_effect = self.proof
        self.adapters.credential_begin.side_effect = self.begin_credential
        self.adapters.credential_end.side_effect = self.end_credential
        self.adapters.relay_begin.side_effect = self.begin_relay
        self.adapters.relay_end.side_effect = self.end_relay

    def resolve_manifest(self, grant, store, run_id, worker_id, generation):
        name = 'oce-runtime-' + hashlib.sha256(run_id.encode()).hexdigest()[:16]
        c.transact(store, c.reserve_test_gateway, run_id, worker_id, generation, name)
        c.transact(store, c.record_test_gateway, run_id, worker_id, generation, 'TestGateway12345')
        c.transact(store, c.ready_test_gateway, run_id, worker_id, generation, 'TestGateway12345',
                   self.manifest['openshell_version'], self.manifest['openshell_build'],
                   'openshell-0123456789abcdef', 'Cluster12345678')
        return self.manifest, str(self.repo)

    def end_gateway(self, store, run_id, worker_id, generation):
        c.transact(store, c.clear_test_gateway, run_id, worker_id, generation, 'TestGateway12345', True)
        return True

    def persist_candidate(self, store, run_id, worker_id, generation, repo, sha, manifest):
        c.transact(store, c.reserve_candidate, run_id, worker_id, generation, sha)
        _, state = store.read()
        ordinal = len(state['runs'][run_id]['attempts']) + 1
        branch = state['runs'][run_id]['candidates'][str(ordinal)]['branch']
        c.transact(store, c.record_candidate, run_id, worker_id, generation, ordinal, branch, sha)
        return True

    def begin_relay(self, store, run_id, worker_id, generation, execution_id):
        namespace = 'oce-relay-' + hashlib.sha256(execution_id.encode()).hexdigest()[:16]
        c.transact(store, c.reserve_relay, run_id, worker_id, generation, execution_id,
                   namespace, namespace + '.apps.example.test')
        c.transact(store, c.record_relay_namespace, run_id, worker_id, generation, execution_id, 'NamespaceUID12345')
        c.transact(store, c.record_relay, run_id, worker_id, generation, execution_id)
        return True

    def end_relay(self, store, run_id, worker_id, generation, execution_id):
        c.transact(store, c.clear_relay, run_id, worker_id, generation, execution_id, True)
        return True

    def begin_credential(self, store, run_id, worker_id, generation, execution_id, manifest):
        c.transact(store, c.reserve_credential, run_id, worker_id, generation, execution_id,
                   manifest['openshell_gateway_id'], 'oce-attempt-test')
        c.transact(store, c.record_credential, run_id, worker_id, generation, execution_id, 'Account12345678', '12345678-1234-1234-1234-123456789abc')
        return True

    def end_credential(self, store, run_id, worker_id, generation, execution_id):
        c.transact(store, c.clear_credential, run_id, worker_id, generation, execution_id, True)
        return True

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def proof(self, _repo, sha, manifest):
        return {'candidate_sha': sha, 'manifest_sha256': oce_manifest.identity(manifest),
                'agent_run_id': 'turn', 'challenge_sha256': 'e' * 64,
                'agent_id': 'agent-123', 'namespace_id': 'namespace-123',
                'runtime_image_id': manifest['runtime_image'].rsplit('@', 1)[1], 'runtime_pod_uid': 'PodUID123',
                'runtime_sandbox_id': 'Sandbox123', 'runtime_namespace': 'openshell-0123456789abcdef-oce-tenant',
                'controller_image': manifest['controller_image'], 'runtime_image': manifest['runtime_image'],
                'openshell_version': manifest['openshell_version'], 'openshell_build': manifest['openshell_build']}

    def candidate(self, content):
        (self.repo / 'install-oce.sh').write_text(content)
        self.git('add', 'install-oce.sh')
        self.git('commit', '-qm', 'fix')
        return str(self.repo), self.git('rev-parse', 'HEAD')

    def test_worker_connects_gateway_lifecycle_to_immutable_resolution(self):
        (self.repo / '.fullsend/policies').mkdir(parents=True)
        (self.repo / '.fullsend/policies/oce-install.yaml').write_text('policy')
        (self.repo / 'scripts').mkdir()
        (self.repo / 'scripts/sandbox-install.sh').write_text('scenario')
        self.git('add', '.')
        self.git('commit', '-qm', 'protected inputs')
        baseline = self.git('rev-parse', 'HEAD')
        name = 'oce-runtime-' + hashlib.sha256(b'run').hexdigest()[:16]
        record = {'id': 'TestGateway12345', 'name': name, 'phase': 'Running', 'status': 'Healthy',
                  'gateway_version': '0.1.12-rhaiv.2', 'generation': 1, 'observed_generation': 1,
                  'namespace': 'openshell-0123456789abcdef', 'cluster_id': 'Cluster12345678',
                  'route_address': 'grpcs://gateway.example.test:443',
                  'oidc': {'issuer': 'https://login.example.test/realms/hypershell'}}
        client = mock.Mock()
        client.create_once.return_value = record['id']
        client.get.return_value = record
        gateway = oce_test_gateway.WorkerGateway(client, mock.Mock(return_value=True))
        registry = mock.Mock()
        registry.chart_envoy.return_value = 'envoyproxy/envoy@sha256:' + 'b' * 64
        def inspect(ref):
            if ref.startswith('ghcr.io/openclaw/'):
                return {'Digest': 'sha256:' + ('c' if 'controller' in ref else 'd') * 64,
                        'Labels': {'org.opencontainers.image.revision': 'a' * 40}}
            if ref.startswith('docker.io/envoyproxy/'):
                return {'Digest': 'sha256:' + 'b' * 64}
            if ref == 'docker.io/library/postgres:18':
                return {'Digest': 'sha256:' + 'e' * 64}
            raise AssertionError('unexpected image reference')
        registry.inspect.side_effect = inspect
        agent_client = mock.Mock()
        agent_client.list_by_name.return_value = [{'name': 'oce-tests', 'id': 'SharedGateway123',
                                                    'owner': 'owner', 'placement': 'cluster', 'ready': True}]
        agent = oce_gateway.WorkerAgentGateway(agent_client, 'owner', 'cluster', lambda _id: True)
        bridge = oce_resolver.WorkerResolution(str(self.repo), baseline, gateway, registry, agent_gateway=agent)
        self.adapters.resolve.side_effect = bridge.resolve
        self.adapters.gateway_end.side_effect = gateway.end
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'publishing')
        run = self.store.state['runs']['run']
        self.assertEqual(run['manifest']['inputs']['source_commit'], baseline)
        self.assertEqual(run['manifest']['inputs']['openshell_gateway_id'], record['id'])
        self.assertEqual(run['test_gateway']['state'], 'removed')
        client.delete_once.assert_called_once_with(record['id'])
        self.assertEqual(run['attempts'][0]['status'], 'pass')

    def test_resolution_journal_failure_still_attempts_cleanup(self):
        self.adapters.resolve.side_effect = ValueError('resolution failed')
        original = self.store.publish
        def fail_abort(parent, state):
            if state['runs']['run']['state'] == 'cleaning':
                raise RuntimeError('journal unavailable')
            return original(parent, state)
        self.store.publish = fail_abort
        with self.assertRaises(RuntimeError):
            oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.adapters.cleanup.assert_called_once()
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.publish.assert_not_called()

    def test_missing_credential_does_not_execute_candidate(self):
        self.adapters.credential_begin.side_effect = None
        self.adapters.credential_begin.return_value = True
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.adapters.execute.assert_not_called()
        self.assertEqual(self.store.state['runs']['run']['attempts'][0]['status'], 'inconclusive')

    def test_uncertain_revocation_blocks_publication_and_keeps_lock(self):
        self.adapters.credential_end.side_effect = RuntimeError('uncertain revocation')
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'cleanup_blocked')
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.publish.assert_not_called()

    def test_worker_uses_real_credential_adapter_and_removes_runner_secret(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = str(Path(temp.name).resolve())
        client = mock.Mock()
        client.list_accounts.return_value = []
        def create(gateway, name, path):
            expires = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)).isoformat()
            data = {'id': 'Account12345678', 'subject': '12345678-1234-1234-1234-123456789abc', 'gateway_id': gateway, 'name': name,
                    'role': 'openshell-admin', 'status': 'ready', 'expires_at': expires,
                    'credential': {'client_secret': 'private-secret', 'client_id': 'client', 'audience': 'aud',
                                   'gateway_endpoint': 'https://gateway.test', 'token_endpoint': 'https://login.test/token',
                                   'grant_type': 'client_credentials'}}
            Path(path).write_text(json.dumps(data))
            os.chmod(path, 0o600)
        client.create_once.side_effect = create
        credentials = oce_worker_credentials.WorkerCredentials(directory, 'TestGateway12345',
                          'https://gateway.test', 'https://login.test/token', client)
        self.adapters.credential_begin.side_effect = credentials.begin
        self.adapters.credential_end.side_effect = credentials.end
        def execute(repo, sha, manifest, execution_id):
            self.assertTrue(Path(credentials.path_for(execution_id)).is_file())
            return 'completed'
        self.adapters.execute.side_effect = execute
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'publishing')
        self.assertEqual(list(Path(directory).iterdir()), [])
        client.delete.assert_called_once()
        self.assertNotIn('private-secret', json.dumps(self.store.state))

    def test_missing_relay_does_not_execute_candidate(self):
        self.adapters.relay_begin.side_effect = None
        self.adapters.relay_begin.return_value = True
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.adapters.execute.assert_not_called()
        self.assertEqual(self.store.state['runs']['run']['attempts'][0]['status'], 'inconclusive')

    def test_uncertain_relay_cleanup_keeps_lock(self):
        self.adapters.relay_end.side_effect = RuntimeError('uncertain relay cleanup')
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'cleanup_blocked')
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.publish.assert_not_called()

    def test_worker_uses_real_relay_adapter_without_seeding_upstream_key_in_journal(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name).resolve()
        key = directory / 'upstream'
        key.write_text('private-upstream-key')
        source = 'print("trusted")\n'
        client = mock.Mock()
        client.get_namespace.side_effect = [None, 'NamespaceUID12345']
        client.create_namespace.return_value = 'NamespaceUID12345'
        client.wait_ready.return_value = True
        client.delete_namespace.return_value = True
        relay = oce_relay_kube.WorkerRelay(str(directory), source, hashlib.sha256(source.encode()).hexdigest(),
                        'apps.example.test', '172.30.0.10', ['1.1.1.1'], str(key), client)
        self.adapters.relay_begin.side_effect = relay.begin
        self.adapters.relay_end.side_effect = relay.end
        def execute(repo, sha, manifest, execution_id):
            info = relay.connection(execution_id)
            self.assertTrue(Path(info['token_file']).is_file())
            self.assertNotEqual(Path(info['token_file']).read_text(), 'private-upstream-key')
            return 'completed'
        self.adapters.execute.side_effect = execute
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'publishing')
        self.assertEqual([x.name for x in directory.iterdir()], ['upstream'])
        self.assertNotIn('private-upstream-key', json.dumps(self.store.state))
        client.delete_namespace.assert_called_once()

    def test_uncertain_runtime_gateway_cleanup_keeps_lock(self):
        self.adapters.gateway_end.side_effect = RuntimeError('uncertain gateway deletion')
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'cleanup_blocked')
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.publish.assert_not_called()

    def test_resolution_failure_removes_recorded_gateway_before_publication(self):
        def fail(grant, store, run_id, worker_id, generation):
            name = 'oce-runtime-' + hashlib.sha256(run_id.encode()).hexdigest()[:16]
            c.transact(store, c.reserve_test_gateway, run_id, worker_id, generation, name)
            c.transact(store, c.record_test_gateway, run_id, worker_id, generation, 'TestGateway12345')
            raise ValueError('resolution failed')
        self.adapters.resolve.side_effect = fail
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'publishing')
        self.assertEqual(self.store.state['runs']['run']['test_gateway']['state'], 'removed')
        self.adapters.publish.assert_called_once()

    def test_unknown_gateway_creation_blocks_publication(self):
        def fail(grant, store, run_id, worker_id, generation):
            name = 'oce-runtime-' + hashlib.sha256(run_id.encode()).hexdigest()[:16]
            c.transact(store, c.reserve_test_gateway, run_id, worker_id, generation, name)
            raise ValueError('creation outcome unknown')
        self.adapters.resolve.side_effect = fail
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'cleanup_blocked')
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.publish.assert_not_called()

    def test_baseline_pass_publishes_only_after_cleanup(self):
        result = oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(result['state'], 'publishing')
        self.assertEqual(self.store.state['runs']['run']['attempts'][0]['status'], 'pass')
        self.assertIsNone(self.store.state['owner'])
        self.adapters.cleanup.assert_called_once()
        self.adapters.publish.assert_called_once()

    def test_worker_calls_fixer_bridge_then_retests_separate_candidate(self):
        (self.repo / 'keycloak.sh').write_text('protected\n')
        (self.repo / 'knowledge').mkdir()
        (self.repo / 'knowledge/gotchas.md').write_text('known details\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'fixer inputs')
        self.base = self.git('rev-parse', 'HEAD')
        self.manifest['source_commit'] = self.base
        def resolve(grant, store, run_id, worker_id, generation):
            c.transact(store, c.record_gateway, run_id, worker_id, generation, 'SharedGateway123')
            return self.resolve_manifest(grant, store, run_id, worker_id, generation)
        self.adapters.resolve.side_effect = resolve
        self.adapters.execute.side_effect = ['fail', 'completed']
        runner = mock.Mock()
        runner.gateway_id = 'SharedGateway123'
        runner.guard_patch.return_value = True
        runner.run.return_value = {'cause': 'script', 'patch':
            '--- a/install-oce.sh\n+++ b/install-oce.sh\n@@ -1 +1 @@\n-baseline\n+fixed\n'}
        bridge = oce_worker_repair.WorkerRepair(str(self.repo.resolve()), self.store, 'run', 'worker', 1,
                                               runner)
        self.adapters.repair.side_effect = bridge.repair
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'publishing')
        attempts = self.store.state['runs']['run']['attempts']
        self.assertEqual([attempt['status'] for attempt in attempts], ['fail', 'pass'])
        self.assertNotEqual(attempts[1]['candidate_sha'], self.base)
        self.assertEqual(attempts[0]['candidate_sha'], self.base)
        self.assertEqual(attempts[0]['failure'], {'failed_step': 'render'})
        runner.run.assert_called_once()

    def test_failed_attempt_is_repaired_and_retested(self):
        repair = self.candidate('fixed\n')
        self.adapters.execute.side_effect = ['fail', 'completed']
        self.adapters.repair.return_value = repair
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        attempts = self.store.state['runs']['run']['attempts']
        self.assertEqual([x['status'] for x in attempts], ['fail', 'pass'])
        self.assertEqual(attempts[1]['candidate_sha'], repair[1])
        self.assertEqual(self.adapters.cleanup.call_count, 2)

    def test_repair_is_not_retested_without_a_confirmed_candidate_ref(self):
        candidate = self.candidate('fixed\n')
        self.adapters.execute.return_value = 'fail'
        self.adapters.repair.return_value = candidate
        self.adapters.persist_candidate.side_effect = None
        self.adapters.persist_candidate.return_value = True
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(len(self.store.state['runs']['run']['attempts']), 1)
        self.assertEqual(self.adapters.execute.call_count, 1)

    def test_unknown_candidate_publication_keeps_the_run_locked(self):
        candidate = self.candidate('fixed\n')
        self.adapters.execute.return_value = 'fail'
        self.adapters.repair.return_value = candidate
        def uncertain(store, run_id, worker_id, generation, repo, sha, manifest):
            c.transact(store, c.reserve_candidate, run_id, worker_id, generation, sha)
            raise RuntimeError('push outcome unknown')
        self.adapters.persist_candidate.side_effect = uncertain
        with self.assertRaises(c.CoordinationError):
            oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertIsNotNone(self.store.state['owner'])
        self.assertEqual(self.store.state['runs']['run']['candidates']['2']['state'], 'creating')
        self.adapters.publish.assert_not_called()

    def test_failed_cleanup_blocks_retry_and_publication(self):
        self.adapters.execute.return_value = 'fail'
        self.adapters.cleanup.return_value = False
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'cleanup_blocked')
        self.assertIsNotNone(self.store.state['owner'])
        self.adapters.repair.assert_not_called()
        self.adapters.publish.assert_not_called()

    def test_three_failed_attempts_do_not_launch_a_fourth(self):
        one = self.candidate('fix one\n')
        two = self.candidate('fix two\n')
        self.adapters.execute.return_value = 'fail'
        self.adapters.repair.side_effect = [one, two]
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(len(self.store.state['runs']['run']['attempts']), 3)
        self.assertEqual(self.adapters.execute.call_count, 3)
        self.assertEqual(self.adapters.repair.call_count, 2)

    def test_missing_verifier_proof_cannot_be_a_pass(self):
        self.adapters.verify.side_effect = None
        self.adapters.verify.return_value = {}
        oce_worker.run(self.store, 'run', 'worker', self.adapters)
        self.assertEqual(self.store.state['runs']['run']['attempts'][0]['status'], 'inconclusive')

    def test_revocation_after_failed_attempt_stops_before_repair(self):
        self.adapters.execute.return_value = 'fail'
        self.adapters.authorized.side_effect = [True, True, True, False]
        self.assertEqual(oce_worker.run(self.store, 'run', 'worker', self.adapters)['state'], 'revoked')
        self.adapters.repair.assert_not_called()
        self.adapters.publish.assert_not_called()
        self.assertIsNone(self.store.state['owner'])


if __name__ == '__main__':
    unittest.main()
