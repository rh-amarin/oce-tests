#!/usr/bin/env python3
"""Protected worker adapter for per-attempt gateway credentials.

The resolver supplies an independently authenticated disposable gateway and
endpoints. Paths and contents stay on the runner; only a non-secret descriptor
is staged for the installer. This adapter does not provide external fencing.
"""
import hashlib
import os
from pathlib import Path

import oce_ephemeral_identity as identity


class WorkerCredentials:
    def __init__(self, directory, gateway_id, gateway_endpoint, token_endpoint, client=None):
        if not isinstance(directory, str) or not os.path.isabs(directory):
            raise identity.CredentialError('private credential directory required')
        self.directory = Path(directory)
        self.gateway_id = gateway_id
        self.gateway_endpoint = gateway_endpoint
        self.token_endpoint = token_endpoint
        self.client = client or identity.HsctlClient()
        self.paths = {}

    def begin(self, store, run_id, worker_id, generation, execution_id, manifest):
        if not isinstance(manifest, dict) or manifest.get('openshell_gateway_id') != self.gateway_id:
            raise identity.CredentialError('gateway is not the pinned test gateway')
        if execution_id in self.paths:
            raise identity.CredentialError('execution credential already exists')
        name = 'gateway-' + hashlib.sha256(execution_id.encode('utf-8')).hexdigest()[:24] + '.json'
        path = str(self.directory / name)
        result = identity.create(store, run_id, worker_id, generation, execution_id, self.gateway_id,
                                 path, self.gateway_endpoint, self.token_endpoint, self.client)
        self.paths[execution_id] = result['path']
        return True

    def path_for(self, execution_id):
        path = self.paths.get(execution_id)
        if not path or not Path(path).is_file() or Path(path).is_symlink():
            raise identity.CredentialError('runner credential is unavailable')
        return path

    def end(self, store, run_id, worker_id, generation, execution_id):
        owned = False
        try:
            _, state = store.read()
            run = state['runs'][run_id]
            owned = (state.get('owner') == {'run_id': run_id, 'worker_id': worker_id, 'generation': generation}
                     and run['attempts'][-1]['execution_id'] == execution_id)
            if not owned:
                raise identity.CredentialUncertain('credential owner changed')
            return identity.revoke(store, run_id, worker_id, generation, execution_id, self.client)
        finally:
            path = self.paths.pop(execution_id, None) if owned else None
            if path:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
