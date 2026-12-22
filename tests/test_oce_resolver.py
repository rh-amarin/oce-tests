#!/usr/bin/env python3
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_resolver as resolver
import oce_test_gateway
import oce_gateway
import oce_coordinator
from test_oce_worker import Store


class ResolverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve()
        env = os.environ.copy()
        env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                    'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.env = env
        self.git('init', '-q')
        (self.repo / '.fullsend/policies').mkdir(parents=True)
        (self.repo / 'scripts').mkdir()
        (self.repo / '.fullsend/policies/oce-install.yaml').write_text('protected policy\n')
        (self.repo / 'scripts/sandbox-install.sh').write_text('protected scenario\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        self.revision = 'a' * 40
        self.registry = mock.Mock()
        self.registry.chart_envoy.return_value = 'envoyproxy/envoy@sha256:' + 'b' * 64
        def inspect(ref):
            if ref.startswith('ghcr.io/openclaw/'):
                return {'Digest': 'sha256:' + ('c' if 'controller' in ref else 'd') * 64,
                        'Labels': {'org.opencontainers.image.revision': self.revision}}
            if ref.startswith('docker.io/envoyproxy/'):
                return {'Digest': 'sha256:' + 'b' * 64}
            if ref == 'docker.io/library/postgres:18':
                return {'Digest': 'sha256:' + 'e' * 64}
            raise AssertionError('unexpected image reference')
        self.registry.inspect.side_effect = inspect
        self.gateway = {'id': 'gateway-1', 'version': 'v1.2.3', 'build': 'build-1', 'ready': True}

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def test_pins_matching_images_and_protected_git_inputs(self):
        (self.repo / '.fullsend/policies/oce-install.yaml').write_text('untrusted working tree')
        result = resolver.resolve(str(self.repo), self.base, 'latest', self.gateway, self.registry)
        self.assertEqual(result['oce_revision'], self.revision)
        self.assertEqual(result['policy_sha256'], hashlib.sha256(b'protected policy\n').hexdigest())
        self.assertEqual(result['envoy_image'], 'docker.io/envoyproxy/envoy@sha256:' + 'b' * 64)
        self.assertIn('@sha256:', result['postgres_image'])

    def test_accepts_observed_gateway_lifecycle_result(self):
        record = {'id': 'TestGateway12345', 'name': 'oce-runtime-test', 'phase': 'Running',
                  'status': 'Healthy', 'gateway_version': '0.1.12-rhaiv.2', 'generation': 2,
                  'observed_generation': 2, 'namespace': 'openshell-0123456789abcdef',
                  'cluster_id': 'Cluster12345678', 'route_address': 'grpcs://gateway.example.test:443',
                  'oidc': {'issuer': 'https://login.example.test/realms/hypershell'}}
        gateway = oce_test_gateway.observe(record, 'TestGateway12345', 'oce-runtime-test')
        result = resolver.resolve(str(self.repo), self.base, 'latest', gateway, self.registry)
        self.assertEqual(result['openshell_gateway_id'], gateway['id'])
        self.assertEqual(result['openshell_version'], gateway['version'])
        self.assertEqual(result['openshell_build'], gateway['build'])
        self.assertNotIn('gateway_endpoint', result)

    def test_worker_resolution_records_gateway_and_pins_requested_channel(self):
        store = Store()
        oce_coordinator.transact(store, oce_coordinator.claim, 'run', 'worker')
        name = 'oce-runtime-' + hashlib.sha256(b'run').hexdigest()[:16]
        record = {'id': 'TestGateway12345', 'name': name, 'phase': 'Running', 'status': 'Healthy',
                  'gateway_version': '0.1.12-rhaiv.2', 'generation': 2, 'observed_generation': 2,
                  'namespace': 'openshell-0123456789abcdef', 'cluster_id': 'Cluster12345678',
                  'route_address': 'grpcs://gateway.example.test:443',
                  'oidc': {'issuer': 'https://login.example.test/realms/hypershell'}}
        client = mock.Mock()
        client.create_once.return_value = record['id']
        client.get.return_value = record
        gateway = oce_test_gateway.WorkerGateway(client, mock.Mock(return_value=True))
        agent_client = mock.Mock()
        agent_client.list_by_name.return_value = [{'name': 'oce-tests', 'id': 'SharedGateway123',
                                                    'owner': 'owner', 'placement': 'cluster', 'ready': True}]
        agent = oce_gateway.WorkerAgentGateway(agent_client, 'owner', 'cluster', lambda _id: True)
        bridge = resolver.WorkerResolution(str(self.repo), self.base, gateway, self.registry, agent_gateway=agent)
        manifest, repo = bridge.resolve(store.state['runs']['run']['grant'], store, 'run', 'worker', 1)
        self.assertEqual(repo, str(self.repo))
        self.assertEqual(manifest['openshell_gateway_id'], record['id'])
        self.assertEqual(store.state['runs']['run']['test_gateway']['state'], 'ready')
        self.assertEqual(manifest['source_commit'], self.base)
        self.registry.inspect.assert_any_call('ghcr.io/openclaw/openclaw-enterprise-controller:latest')

    def test_worker_resolution_does_not_create_gateway_for_stale_owner_or_changed_request(self):
        store = Store()
        oce_coordinator.transact(store, oce_coordinator.claim, 'run', 'worker')
        gateway = mock.Mock()
        agent_client = mock.Mock()
        agent_client.list_by_name.return_value = [{'name': 'oce-tests', 'id': 'SharedGateway123',
                                                    'owner': 'owner', 'placement': 'cluster', 'ready': True}]
        agent = oce_gateway.WorkerAgentGateway(agent_client, 'owner', 'cluster', lambda _id: True)
        bridge = resolver.WorkerResolution(str(self.repo), self.base, gateway, self.registry, agent_gateway=agent)
        grant = store.state['runs']['run']['grant']
        with self.assertRaises(resolver.ResolverError):
            bridge.resolve(grant, store, 'run', 'stale-worker', 1)
        with self.assertRaises(resolver.ResolverError):
            bridge.resolve({**grant, 'request': {'oce_channel': 'other'}}, store, 'run', 'worker', 1)
        oce_coordinator.transact(store, oce_coordinator.reserve_test_gateway, 'run', 'worker', 1,
                                 'oce-runtime-' + hashlib.sha256(b'run').hexdigest()[:16])
        with self.assertRaises(resolver.ResolverError):
            bridge.resolve(grant, store, 'run', 'worker', 1)
        interrupted = Store()
        oce_coordinator.transact(interrupted, oce_coordinator.claim, 'run', 'worker')
        oce_coordinator.transact(interrupted, oce_coordinator.interrupt, 'run', 'cancelled')
        with self.assertRaises(resolver.ResolverError):
            bridge.resolve(interrupted.state['runs']['run']['grant'], interrupted, 'run', 'worker', 1)
        gateway.begin.assert_not_called()

    def test_mismatched_image_revisions_and_unpinned_envoy_fail_closed(self):
        original = self.registry.inspect.side_effect
        def mismatch(ref):
            value = original(ref)
            if 'enterprise-runtime' in ref:
                value['Labels']['org.opencontainers.image.revision'] = 'f' * 40
            return value
        self.registry.inspect.side_effect = mismatch
        with self.assertRaises(resolver.ResolverError):
            resolver.resolve(str(self.repo), self.base, 'latest', self.gateway, self.registry)
        self.registry.inspect.side_effect = original
        self.registry.chart_envoy.return_value = 'envoyproxy/envoy:latest'
        with self.assertRaises(resolver.ResolverError):
            resolver.resolve(str(self.repo), self.base, 'latest', self.gateway, self.registry)

    def test_unready_gateway_and_invalid_channel_are_rejected(self):
        with self.assertRaises(resolver.ResolverError):
            resolver.resolve(str(self.repo), self.base, 'latest;command', self.gateway, self.registry)
        with self.assertRaises(resolver.ResolverError):
            resolver.resolve(str(self.repo), self.base, 'latest', {**self.gateway, 'ready': False}, self.registry)


if __name__ == '__main__':
    unittest.main()
