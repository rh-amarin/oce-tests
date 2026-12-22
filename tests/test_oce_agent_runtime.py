#!/usr/bin/env python3
import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_agent_runtime as runtime
import oce_manifest
from test_oce_manifest import sample


class AgentRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.manifest = sample()
        self.manifest['openshell_gateway_id'] = 'TestGateway12345'
        self.agent, self.namespace = 'agent-123', 'namespace-123'
        self.gateway = {'state': 'ready', 'id': 'TestGateway12345', 'cluster_id': 'Cluster12345678',
                        'namespace': 'openshell-0123456789abcdef'}
        self.tenant = {'metadata': {'name': 'oce-tenant', 'uid': 'TenantUID123',
                                    'labels': {'openclaw.dev/namespace': self.namespace}}}
        self.name = 'oc-' + hashlib.sha256(self.agent.encode()).hexdigest()[:16]
        self.ns = self.gateway['namespace'] + '-oce-tenant'
        self.sandbox = {'metadata': {'name': self.name, 'id': 'Sandbox123',
                                     'annotations': {'openclaw.dev/agent-id': self.agent,
                                                     'openclaw.dev/namespace-id': self.namespace}},
                        'status': {'phase': 'SANDBOX_PHASE_READY', 'agentPod': 'sandbox-pod'},
                        'spec': {'template': {'image': self.manifest['runtime_image']}}}
        self.resource = {'apiVersion': 'agents.x-k8s.io/v1alpha1', 'kind': 'Sandbox',
                         'metadata': {'name': self.name, 'namespace': self.ns, 'uid': 'SandboxUID123'}}
        self.digest = self.manifest['runtime_image'].rsplit('@', 1)[1]
        self.pod = {'metadata': {'name': 'sandbox-pod', 'namespace': self.ns, 'uid': 'PodUID123',
                                 'labels': {'agents.x-k8s.io/sandbox-name-hash': 'hash'},
                                 'ownerReferences': [{'controller': True, 'kind': 'Sandbox',
                                                      'name': self.name, 'uid': 'SandboxUID123'}]},
                    'spec': {'containers': [{'name': 'runtime', 'image': self.manifest['runtime_image']}]},
                    'status': {'phase': 'Running', 'conditions': [{'type': 'Ready', 'status': 'True'}],
                               'containerStatuses': [{'name': 'runtime', 'ready': True, 'state': {'running': {}},
                                                      'imageID': 'docker-pullable://example.invalid/image@' + self.digest}]}}

    def verify(self, **changes):
        args = {'manifest': self.manifest, 'gateway': self.gateway, 'tenant': self.tenant,
                'agent_id': self.agent, 'namespace_id': self.namespace, 'sandbox': self.sandbox,
                'sandbox_resource': self.resource, 'pod': self.pod, 'allowed_digests': {self.digest}}
        args.update(changes)
        return runtime.verify(**args)

    def test_binds_agent_sandbox_cr_pod_and_actual_image(self):
        result = self.verify()
        self.assertEqual(result['runtime_image_id'], self.digest)
        self.assertEqual(result['runtime_pod_uid'], 'PodUID123')
        self.assertEqual(result['agent_id'], self.agent)

    def test_wrong_owner_annotation_pod_or_image_fails_closed(self):
        for field in ('annotation', 'owner', 'image', 'pod', 'tenant'):
            sandbox, pod, tenant = copy.deepcopy(self.sandbox), copy.deepcopy(self.pod), copy.deepcopy(self.tenant)
            if field == 'annotation': sandbox['metadata']['annotations']['openclaw.dev/agent-id'] = 'other'
            if field == 'owner': pod['metadata']['ownerReferences'][0]['uid'] = 'other'
            if field == 'image': pod['status']['containerStatuses'][0]['imageID'] = 'sha256:' + 'b' * 64
            if field == 'pod': pod['metadata']['name'] = 'other'
            if field == 'tenant': tenant['metadata']['labels']['openclaw.dev/namespace'] = 'other'
            with self.subTest(field=field), self.assertRaises(runtime.RuntimeError):
                self.verify(sandbox=sandbox, pod=pod, tenant=tenant)

    def test_verified_platform_child_digest_is_accepted(self):
        child = 'sha256:' + 'b' * 64
        pod = copy.deepcopy(self.pod)
        pod['status']['containerStatuses'][0]['imageID'] = child
        self.assertEqual(self.verify(pod=pod, allowed_digests={self.digest, child})['runtime_image_id'], child)
        with self.assertRaises(runtime.RuntimeError):
            self.verify(pod=pod, allowed_digests={child})

    def test_spoke_reads_only_the_bound_resource_and_pod(self):
        spoke = mock.Mock()
        spoke.cluster_id = 'Cluster12345678'
        spoke._run.side_effect = [json.dumps(self.resource).encode(), json.dumps(self.pod).encode()]
        result = runtime.SpokeRuntime(spoke).verify(self.manifest, self.gateway, self.tenant,
                     self.agent, self.namespace, self.sandbox, {self.digest})
        self.assertEqual(result['result'], 'pass')
        self.assertEqual(spoke._run.call_args_list[0].args, ('-n', self.ns, 'get', 'sandbox.agents.x-k8s.io', self.name, '-o', 'json'))
        spoke.cluster_id = 'OtherCluster123'
        with self.assertRaises(runtime.RuntimeError):
            runtime.SpokeRuntime(spoke).verify(self.manifest, self.gateway, self.tenant,
                     self.agent, self.namespace, self.sandbox, {self.digest})

    def test_observe_fetches_sandbox_only_from_the_bound_gateway(self):
        spoke = mock.Mock()
        spoke.cluster_id = 'Cluster12345678'
        spoke._run.side_effect = [json.dumps(self.resource).encode(), json.dumps(self.pod).encode()]
        reader = mock.Mock()
        reader.gateway_id = 'TestGateway12345'
        reader.get.return_value = self.sandbox
        result = runtime.SpokeRuntime(spoke).observe(self.manifest, self.gateway, self.tenant,
                    self.agent, self.namespace, reader, {self.digest})
        self.assertEqual(result['result'], 'pass')
        reader.get.assert_called_once_with('oce-tenant', self.agent)
        reader.gateway_id = 'OtherGateway123'
        with self.assertRaises(runtime.RuntimeError):
            runtime.SpokeRuntime(spoke).observe(self.manifest, self.gateway, self.tenant,
                    self.agent, self.namespace, reader, {self.digest})

    def test_grpc_reader_derives_the_agent_sandbox_name(self):
        info = {'id': 'TestGateway12345', 'ready': True, 'gateway_endpoint': 'https://gateway.example.test'}
        reader = runtime.GrpcSandboxRead('disposable-gateway', info, lambda: 'token')
        with mock.patch.object(reader.client, 'get_sandbox', return_value=self.sandbox) as get:
            self.assertEqual(reader.get('oce-tenant', self.agent), self.sandbox)
            get.assert_called_once_with('disposable-gateway', 'oce-tenant', self.name)

    def test_combines_only_the_same_agent_and_pinned_images(self):
        observation = self.verify()
        challenge = {'result': 'pass', 'agent_id': self.agent, 'namespace_id': self.namespace,
                     'run_id': 'turn-1', 'challenge_sha256': 'e' * 64}
        deployment = {'result': 'pass', 'controller_image': self.manifest['controller_image'],
                      'running_pods_verified': True}
        proof = runtime.combine(self.manifest, 'a' * 40, deployment, challenge, observation)
        self.assertEqual(proof['manifest_sha256'], oce_manifest.identity(self.manifest))
        with self.assertRaises(runtime.RuntimeError):
            runtime.combine(self.manifest, 'a' * 40, deployment, {**challenge, 'agent_id': 'other'}, observation)
        with self.assertRaises(runtime.RuntimeError):
            runtime.combine(self.manifest, 'a' * 40, {**deployment, 'running_pods_verified': False}, challenge, observation)


if __name__ == '__main__':
    unittest.main()
