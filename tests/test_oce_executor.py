#!/usr/bin/env python3
import hashlib
import json
from types import SimpleNamespace
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_oce_manifest import sample as sample_manifest
import oce_executor as executor
import oce_grpc_exec


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.source = self.root / 'candidate'
        (self.source / 'scripts').mkdir(parents=True)
        (self.source / 'install-oce.sh').write_text('echo installer\n')
        (self.source / 'scripts/sandbox-install.sh').write_text('echo runner\n')
        (self.source / '.git').mkdir()
        (self.source / '.git/secret').write_text('must not upload')
        self.inputs = self.root / 'input'
        self.inputs.mkdir()
        (self.inputs / 'gateway.json').write_text('{}')
        (self.inputs / 'oidc.json').write_text('{}')
        (self.inputs / 'callback-ca.pem').write_text('public certificate')
        (self.inputs / 'secret').write_text('must not upload')
        self.policy = self.root / 'policy.yaml'
        self.policy.write_text('version: 1\n')
        pin = 'example.invalid/image@sha256:' + 'a' * 64
        self.env = {'OCE_PREFIX': 'fs1', 'OCE_GATEWAY_IP': '10.0.0.1', 'OCE_CHANNEL': 'latest',
                    'OCE_CONTROLLER_IMAGE': pin, 'OCE_RUNTIME_IMAGE': pin, 'ENVOY_IMAGE': pin, 'POSTGRES_IMAGE': pin}
        self.digest = hashlib.sha256((self.source / 'install-oce.sh').read_bytes()).hexdigest()
        self.manifest = sample_manifest()
        self.manifest['sandbox_image'] = executor.SANDBOX_IMAGE
        self.manifest['policy_sha256'] = hashlib.sha256(self.policy.read_bytes()).hexdigest()
        self.manifest['scenario_sha256'] = hashlib.sha256((self.source / 'scripts/sandbox-install.sh').read_bytes()).hexdigest()
        self.client = mock.Mock()
        self.client.list_names.return_value = set()
        self.client.exec.return_value = 0

    def run_attempt(self, **overrides):
        args = {'gateway': 'disposable-test-gateway', 'name': 'oce-attempt-123',
                'candidate': self.source, 'installer_sha256': self.digest, 'manifest': self.manifest, 'inputs': self.inputs,
                'policy': self.policy, 'environment': self.env}
        args.update(overrides)
        return executor.run_attempt(self.client, **args)

    def test_runs_fixed_command_without_llm_and_uploads_only_approved_files(self):
        def upload(_gateway, _name, source, destination):
            source = pathlib.Path(source)
            if destination == '/sandbox/oce-workspace':
                self.assertFalse((source / '.git').exists())
            if destination == '/tmp/oce-input':
                self.assertEqual({p.name for p in source.iterdir()}, {'gateway.json', 'oidc.json', 'callback-ca.pem'})
        self.client.upload.side_effect = upload
        result = self.run_attempt()
        self.assertEqual(result['result'], 'installer_completed')
        args = self.client.exec.call_args.args
        self.assertEqual(args[-1][-1], self.digest)
        self.assertIn('scripts/sandbox-install.sh', args[-1][2])
        self.client.delete.assert_called_once()
        self.assertEqual(self.client.list_names.call_count, 2)

    def test_shared_agent_gateway_is_rejected_before_creation(self):
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt(gateway='oce-tests')
        self.client.create.assert_not_called()

    def test_mismatched_script_or_unpinned_image_is_rejected(self):
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt(installer_sha256='0' * 64)
        invalid = dict(self.env, OCE_RUNTIME_IMAGE='floating:latest')
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt(environment=invalid)
        self.client.create.assert_not_called()

    def test_changed_policy_or_entrypoint_is_rejected(self):
        self.policy.write_text('modified')
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt()
        self.policy.write_text('version: 1\n')
        (self.source / 'scripts/sandbox-install.sh').write_text('modified')
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt()
        self.client.create.assert_not_called()

    def test_invalid_inference_proxy_host_is_rejected(self):
        invalid = dict(self.env, OCE_INFERENCE_PROXY_HOST='attacker.invalid')
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt(environment=invalid)
        self.client.create.assert_not_called()

    def test_unknown_create_does_not_retry_or_delete(self):
        self.client.create.side_effect = TimeoutError()
        with self.assertRaises(executor.CleanupUncertain):
            self.run_attempt()
        self.client.create.assert_called_once()
        self.client.delete.assert_not_called()

    def test_exec_failure_is_inconclusive_and_cleanup_is_checked(self):
        self.client.exec.return_value = 1
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt()
        self.client.delete.assert_called_once()
        self.assertEqual(self.client.list_names.call_count, 2)

    def test_confirmed_remote_failure_is_distinct_from_transport_failure(self):
        self.client.exec.return_value = oce_grpc_exec.ExecExit(7, 'render')
        result = self.run_attempt()
        self.assertEqual(result['result'], 'installer_failed')
        self.assertEqual(result['failed_step'], 'render')
        self.client.delete.assert_called_once()

    def test_upload_error_still_deletes_and_confirms_absence(self):
        self.client.upload.side_effect = RuntimeError('private content')
        with self.assertRaises(executor.ExecutionError) as error:
            self.run_attempt()
        self.assertNotIn('private content', str(error.exception))
        self.client.delete.assert_called_once()
        self.assertEqual(self.client.list_names.call_count, 2)

    def test_failed_or_uncertain_deletion_blocks_progress(self):
        self.client.list_names.side_effect = [set(), {'oce-attempt-123'}]
        with self.assertRaises(executor.CleanupUncertain):
            self.run_attempt()

    def test_preexisting_sandbox_is_not_deleted(self):
        self.client.list_names.return_value = {'oce-attempt-123'}
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt()
        self.client.create.assert_not_called()
        self.client.delete.assert_not_called()

    def test_symlink_is_rejected_before_creation(self):
        (self.source / 'bad-link').symlink_to('/etc/passwd')
        with self.assertRaises(executor.ExecutionError):
            self.run_attempt()
        self.client.create.assert_not_called()


class ClientTests(unittest.TestCase):
    @mock.patch('oce_executor.subprocess.run')
    def test_listing_paginates_and_clears_gateway_overrides(self, run):
        pages = [
            {'sandboxes': [{'name': 'one'}], 'next_page_token': 'next'},
            {'sandboxes': [{'name': 'two'}], 'next_page_token': ''},
        ]
        run.side_effect = [SimpleNamespace(returncode=0, stdout=json.dumps(page).encode()) for page in pages]
        with mock.patch.dict('os.environ', {'OPENSHELL_GATEWAY_ENDPOINT': 'https://bad', 'OPENSHELL_GATEWAY_INSECURE': 'true'}):
            self.assertEqual(executor.OpenShellClient().list_names('approved'), {'one', 'two'})
        self.assertNotIn('OPENSHELL_GATEWAY_ENDPOINT', run.call_args.kwargs['env'])
        self.assertNotIn('OPENSHELL_GATEWAY_INSECURE', run.call_args.kwargs['env'])
        self.assertIn('--page-token', run.call_args.args[0])

    @mock.patch('oce_executor.subprocess.run')
    def test_listing_rejects_repeated_page_token(self, run):
        page = {'sandboxes': [], 'next_page_token': 'same'}
        run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(page).encode())
        with self.assertRaises(executor.ExecutionError):
            executor.OpenShellClient().list_names('approved')


if __name__ == '__main__':
    unittest.main()
