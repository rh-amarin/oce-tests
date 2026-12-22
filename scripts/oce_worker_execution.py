#!/usr/bin/env python3
"""Protected bridge from a worker attempt to the deterministic executor.

The setup adapter performs privileged, fenced preparation and cleanup; this
module enforces source, relay, input and image identities before launching.
It does not itself provision a cluster, authenticate evidence or merge a PR.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile

import oce_candidate
import oce_executor
import oce_grpc_exec


class ExecutionAdapterError(ValueError):
    pass


def _check_inputs(directory, gateway_id):
    root = Path(directory)
    if not root.is_absolute():
        raise ExecutionAdapterError('runner input directory is invalid')
    try:
        files = {name: root / name for name in ('gateway.json', 'oidc.json', 'callback-ca.pem')}
        if any(not path.is_file() or path.is_symlink() or path.stat().st_size > 100_000 for path in files.values()):
            raise ValueError
        gateway = json.loads(files['gateway.json'].read_bytes())
        oidc = json.loads(files['oidc.json'].read_bytes())
        if not isinstance(gateway, dict) or gateway.get('gateway_id') != gateway_id or not isinstance(oidc, dict):
            raise ValueError
        allowed = {'gateway_endpoint', 'token_endpoint', 'client_id', 'audience', 'scope', 'issuer', 'gateway_name'}
        if set(gateway) != {'name', 'gateway_id', 'gateway_name', 'credential'} or not isinstance(gateway['credential'], dict):
            raise ValueError
        if set(gateway['credential']) != allowed:
            raise ValueError
        if b'PRIVATE KEY' in files['callback-ca.pem'].read_bytes():
            raise ValueError
        def no_secret(value):
            if isinstance(value, dict):
                return all('secret' not in str(key).lower() and 'password' not in str(key).lower() and no_secret(item)
                           for key, item in value.items())
            if isinstance(value, list):
                return all(no_secret(item) for item in value)
            return True
        if not no_secret(gateway) or not no_secret(oidc):
            raise ValueError
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        raise ExecutionAdapterError('runner inputs are invalid or contain secret fields') from None
    return str(root)


class WorkerExecution:
    def __init__(self, directory, gateway, policy, credentials, relay, setup, client, *, grant):
        if not isinstance(directory, str) or not os.path.isabs(directory) or not isinstance(policy, str) or not os.path.isabs(policy):
            raise ExecutionAdapterError('protected runner paths are required')
        try:
            issue, request = grant['issue_number'], grant['request']
            if (type(issue) is not int or issue < 1 or not isinstance(request, dict) or
                    set(request) != {'oce_channel'} or not isinstance(request['oce_channel'], str) or
                    not oce_executor.CHANNEL.fullmatch(request['oce_channel'])):
                raise ValueError
            prefix = 'fs' + str(issue)
            if not oce_executor.PREFIX.fullmatch(prefix):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ExecutionAdapterError('invalid authorized execution request') from None
        self.prefix, self.channel = prefix, request['oce_channel']
        self.directory, self.gateway, self.policy = directory, gateway, policy
        self.credentials, self.relay, self.setup, self.client = credentials, relay, setup, client
        self.prepared = {}

    def execute(self, repo, sha, manifest, execution_id):
        if execution_id in self.prepared:
            raise ExecutionAdapterError('attempt was already prepared')
        credential_path = self.credentials.path_for(execution_id)
        relay = self.relay.connection(execution_id)
        identity = oce_candidate.source_identity(repo, manifest['source_commit'], sha)
        prepared = self.setup.prepare(execution_id, manifest, credential_path, relay,
                                      prefix=self.prefix, channel=self.channel)
        if not isinstance(prepared, dict) or set(prepared) != {'inputs', 'environment'}:
            raise ExecutionAdapterError('protected attempt preparation failed')
        inputs = _check_inputs(prepared['inputs'], manifest['openshell_gateway_id'])
        environment = prepared['environment']
        if (not isinstance(environment, dict) or environment.get('OCE_INFERENCE_PROXY_HOST') != relay['host'] or
                environment.get('OCE_PREFIX') != self.prefix or environment.get('OCE_CHANNEL') != self.channel):
            raise ExecutionAdapterError('attempt is not bound to its authorized request and relay')
        self.prepared[execution_id] = prepared
        with tempfile.TemporaryDirectory(prefix='oce-source-', dir=self.directory) as tmp:
            destination = str(Path(tmp) / 'source')
            materialized = oce_candidate.materialize_candidate(repo, manifest['source_commit'], sha, destination)
            if materialized != identity:
                raise ExecutionAdapterError('materialized candidate identity changed')
            name = 'oce-attempt-' + hashlib.sha256(execution_id.encode()).hexdigest()[:24]
            result = oce_executor.run_attempt(self.client, gateway=self.gateway, name=name,
                candidate=destination, installer_sha256=identity['installer_sha256'], manifest=manifest,
                inputs=inputs, policy=self.policy, environment=environment)
        if result.get('result') == 'installer_failed':
            step = result.get('failed_step')
            if step is not None and (not isinstance(step, str) or not oce_grpc_exec.STAGE.fullmatch(
                    ('OCE installation: FAIL (failed step: ' + step + ')').encode('utf-8'))):
                raise ExecutionAdapterError('invalid failure stage')
            self.prepared[execution_id]['failed_step'] = step
            return 'fail'
        if result.get('result') != 'installer_completed':
            raise ExecutionAdapterError('installer outcome is not complete')
        return 'completed'

    def failure_for(self, execution_id):
        """Return only a fixed stage name; raw sandbox output remains private."""
        attempt = self.prepared.get(execution_id)
        if not isinstance(attempt, dict) or 'failed_step' not in attempt:
            raise ExecutionAdapterError('confirmed failure is unavailable')
        return {'failed_step': attempt['failed_step']}
