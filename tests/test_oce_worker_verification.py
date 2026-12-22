#!/usr/bin/env python3
import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_worker_verification as worker
import oce_manifest
from test_oce_agent_runtime import AgentRuntimeTests


class VerificationTests(unittest.TestCase):
    def setUp(self):
        fixture = AgentRuntimeTests()
        fixture.setUp()
        self.__dict__.update({key: value for key, value in fixture.__dict__.items() if not key.startswith('_')})
        self.fixture = fixture
        self.sha = 'a' * 40
        self.execution = 'run-attempt-1'
        self.state = {'owner': {'run_id': 'run', 'worker_id': 'worker', 'generation': 1}, 'runs': {'run': {
            'state': 'testing', 'grant': {'issue_number': 7}, 'manifest': {'sha256': oce_manifest.identity(self.manifest)},
            'test_gateway': self.gateway, 'attempts': [{'execution_id': self.execution, 'candidate_sha': self.sha,
                'status': 'reserved', 'credential': {'state': 'active', 'gateway_id': self.gateway['id'], 'subject': 'subject'},
                'relay': {'state': 'active', 'namespace_uid': 'namespace-uid'}}]}}}
        self.store = mock.Mock()
        self.store.read.side_effect = lambda: (1, copy.deepcopy(self.state))
        self.installation = mock.Mock(kubeconfig='/protected/install-kubeconfig', server=worker.oce_executor.API)
        self.spoke = mock.Mock(cluster_id=self.gateway['cluster_id'])
        self.reader = mock.Mock(gateway_id=self.gateway['id'])
        self.post = mock.Mock(return_value={'agent_id': self.agent, 'namespace_id': self.namespace, 'tenant': self.tenant})
        self.submit = mock.Mock(side_effect=lambda execution, namespace, agent, prompt: {'runId': 'turn-1',
            'outcome': {'status': 'ok', 'terminalReply': {'text': prompt.rsplit(' ', 1)[-1]}}})
        self.adapter = worker.WorkerVerification(self.store, 'run', 'worker', 1, self.installation, self.spoke,
                                                 self.reader, self.post, self.submit,
                                                 resolve_digests=lambda image: {image.rsplit('@', 1)[1]})
        self.stack = __import__('contextlib').ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(worker.oce_candidate, 'source_identity'))
        self.deploy = self.stack.enter_context(mock.patch.object(worker.oce_verify_deployments, 'read_deployment'))
        self.stack.enter_context(mock.patch.object(worker.oce_verify_deployments, 'read_workloads'))
        self.stack.enter_context(mock.patch.object(worker.oce_verify_deployments, 'verify_running_pods', return_value={
            'result': 'pass', 'controller_image': self.manifest['controller_image'], 'running_pods_verified': True}))
        observation = self.fixture.verify()
        self.stack.enter_context(mock.patch.object(worker.oce_agent_runtime.SpokeRuntime, 'observe', return_value=observation))

    def test_builds_proof_using_distinct_install_and_gateway_clusters(self):
        result = self.adapter.verify('/repo', self.sha, self.manifest)
        self.assertEqual(result['agent_id'], self.agent)
        self.assertEqual(result['candidate_sha'], self.sha)
        self.assertEqual(self.deploy.call_args_list[0].args[1], '/protected/install-kubeconfig')
        self.assertEqual(self.submit.call_args.args[0], self.execution)

    def test_interrupt_and_ownership_changes_fail_closed(self):
        for change in ('interrupt', 'owner', 'credential', 'gateway'):
            with self.subTest(change=change):
                original = copy.deepcopy(self.state)
                if change == 'interrupt': self.state['runs']['run']['interrupt'] = 'revoked'
                if change == 'owner': self.state['owner']['generation'] = 2
                if change == 'credential': self.state['runs']['run']['attempts'][0]['credential']['state'] = 'revoked'
                if change == 'gateway': self.reader.gateway_id = 'OtherGateway'
                with self.assertRaises(worker.VerificationAdapterError):
                    self.adapter.verify('/repo', self.sha, self.manifest)
                self.state = original
                self.reader.gateway_id = self.gateway['id']
        self.post.assert_not_called()

    def test_interruption_during_post_install_prevents_a_new_turn(self):
        def interrupt(*args):
            self.state['runs']['run']['interrupt'] = 'revoked'
            return {'agent_id': self.agent, 'namespace_id': self.namespace, 'tenant': self.tenant}
        self.post.side_effect = interrupt
        with self.assertRaises(worker.VerificationAdapterError):
            self.adapter.verify('/repo', self.sha, self.manifest)
        self.submit.assert_not_called()

    def test_interruption_during_challenge_rejects_proof(self):
        def interrupt(*args):
            self.state['runs']['run']['interrupt'] = 'revoked'
            return {'runId': 'turn-1', 'outcome': {'status': 'ok', 'terminalReply': {'text': args[-1].rsplit(' ', 1)[-1]}}}
        self.submit.side_effect = interrupt
        with self.assertRaises(worker.VerificationAdapterError):
            self.adapter.verify('/repo', self.sha, self.manifest)


if __name__ == '__main__':
    unittest.main()
