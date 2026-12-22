#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_worker_execution as execution
from test_oce_worker import WorkerTests


class ExecutionAdapterTests(unittest.TestCase):
    def setUp(self):
        WorkerTests.setUp(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.inputs = self.root / 'input'
        self.inputs.mkdir()
        descriptor = {'name': 'test', 'gateway_id': 'TestGateway12345', 'gateway_name': 'test',
                      'credential': {key: None for key in ('gateway_endpoint','token_endpoint','client_id','audience','scope','issuer','gateway_name')}}
        (self.inputs / 'gateway.json').write_text(json.dumps(descriptor))
        (self.inputs / 'oidc.json').write_text('{}')
        (self.inputs / 'callback-ca.pem').write_text('public certificate')
        self.credentials = mock.Mock()
        self.credentials.path_for.return_value = str(self.root / 'private-gateway.json')
        self.relay = mock.Mock()
        self.relay.connection.return_value = {'host': 'oce-relay-0123456789abcdef.apps.example.test',
                                               'token_file': str(self.root / 'token')}
        self.setup = mock.Mock()
        self.setup.prepare.return_value = {'inputs': str(self.inputs), 'environment': {
            'OCE_INFERENCE_PROXY_HOST': self.relay.connection.return_value['host'],
            'OCE_PREFIX': 'fs7', 'OCE_CHANNEL': 'latest'}}
        self.client = mock.Mock()
        self.adapter = execution.WorkerExecution(str(self.root), 'disposable-gateway', str(self.root / 'policy'),
                                                self.credentials, self.relay, self.setup, self.client,
                                                grant=self.store.state['runs']['run']['grant'])

    git = WorkerTests.git
    proof = WorkerTests.proof
    resolve_manifest = WorkerTests.resolve_manifest
    end_gateway = WorkerTests.end_gateway
    begin_credential = WorkerTests.begin_credential
    end_credential = WorkerTests.end_credential
    persist_candidate = WorkerTests.persist_candidate
    begin_relay = WorkerTests.begin_relay
    end_relay = WorkerTests.end_relay

    @mock.patch('oce_worker_execution.oce_executor.run_attempt')
    def test_baseline_is_materialized_and_bound_to_relay(self, run):
        run.return_value = {'result': 'installer_completed'}
        self.assertEqual(self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec'), 'completed')
        self.assertEqual(run.call_args.kwargs['manifest'], self.manifest)
        self.assertEqual(run.call_args.kwargs['environment']['OCE_INFERENCE_PROXY_HOST'],
                         self.relay.connection.return_value['host'])
        with self.assertRaises(execution.ExecutionAdapterError):
            self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec')

    @mock.patch('oce_worker_execution.oce_executor.run_attempt')
    def test_confirmed_installer_failure_can_trigger_repair(self, run):
        run.return_value = {'result': 'installer_failed', 'failed_step': 'render'}
        self.assertEqual(self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec'), 'fail')
        self.assertEqual(self.adapter.failure_for('exec'), {'failed_step': 'render'})

    @mock.patch('oce_worker_execution.oce_executor.run_attempt')
    def test_invalid_failure_stage_is_not_exposed(self, run):
        run.return_value = {'result': 'installer_failed', 'failed_step': 'private-secret'}
        with self.assertRaises(execution.ExecutionAdapterError):
            self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec')
        with self.assertRaises(execution.ExecutionAdapterError):
            self.adapter.failure_for('exec')

    @mock.patch('oce_worker_execution.oce_executor.run_attempt')
    def test_different_issue_prefix_or_channel_cannot_launch(self, run):
        env = self.setup.prepare.return_value['environment']
        for field, invalid in [('OCE_PREFIX', 'fs8'), ('OCE_CHANNEL', 'older')]:
            old = env[field]
            env[field] = invalid
            with self.assertRaises(execution.ExecutionAdapterError):
                self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec')
            env[field] = old
        run.assert_not_called()

    @mock.patch('oce_worker_execution.oce_executor.run_attempt')
    def test_untrusted_relay_or_secret_fields_do_not_launch(self, run):
        self.setup.prepare.return_value['environment']['OCE_INFERENCE_PROXY_HOST'] = 'attacker.invalid'
        with self.assertRaises(execution.ExecutionAdapterError):
            self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec')
        self.setup.prepare.return_value['environment']['OCE_INFERENCE_PROXY_HOST'] = self.relay.connection.return_value['host']
        descriptor = json.loads((self.inputs / 'gateway.json').read_text())
        descriptor['credential']['client_secret'] = 'private'
        (self.inputs / 'gateway.json').write_text(json.dumps(descriptor))
        with self.assertRaises(execution.ExecutionAdapterError):
            self.adapter.execute(str(self.repo), self.base, self.manifest, 'exec')
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
