#!/usr/bin/env python3
"""Resolve one immutable OCE/OpenShell test manifest from trusted inputs.

The caller authenticates the protected source commit and HyperShell gateway
record. No credential, model output, candidate file, or mutable version tag
is recorded as a test result.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile

import oce_candidate
import oce_executor
import oce_manifest

CHANNEL = re.compile(r'^[a-z0-9][a-z0-9._-]{0,31}$')
DIGEST = re.compile(r'^sha256:[0-9a-f]{64}$')
OCE_SOURCE = 'https://github.com/openclaw/openclaw-enterprise.git'


class ResolverError(ValueError):
    pass


def _image_ref(repository, digest):
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ResolverError('registry did not return an immutable image digest')
    return repository + '@' + digest


def resolve(repo, source_commit, channel, gateway, registry):
    if not os.path.isabs(repo) or not isinstance(channel, str) or not CHANNEL.fullmatch(channel):
        raise ResolverError('invalid protected repository or OCE channel')
    if not isinstance(gateway, dict) or not {'id', 'version', 'build', 'ready'} <= set(gateway) or gateway['ready'] is not True:
        raise ResolverError('test gateway identity is unavailable')
    try:
        oce_candidate._commit(repo, source_commit)
        controller_repo = 'ghcr.io/openclaw/openclaw-enterprise-controller'
        runtime_repo = 'ghcr.io/openclaw/openclaw-enterprise-runtime'
        controller = registry.inspect(controller_repo + ':' + channel)
        runtime = registry.inspect(runtime_repo + ':' + channel)
        if not isinstance(controller, dict) or not isinstance(runtime, dict):
            raise ResolverError('registry response is invalid')
        controller_revision = (controller.get('Labels') or {}).get('org.opencontainers.image.revision')
        runtime_revision = (runtime.get('Labels') or {}).get('org.opencontainers.image.revision')
        if (not isinstance(controller_revision, str) or not oce_manifest.SHA.fullmatch(controller_revision) or
                controller_revision != runtime_revision):
            raise ResolverError('OCE image source revisions do not match')
        envoy = registry.chart_envoy(controller_revision)
        if not isinstance(envoy, str) or not re.fullmatch(r'[A-Za-z0-9._:/-]+@sha256:[0-9a-f]{64}', envoy):
            raise ResolverError('OCE chart does not contain a pinned Envoy image')
        if '.' not in envoy.split('/', 1)[0] and ':' not in envoy.split('/', 1)[0]:
            envoy = 'docker.io/' + envoy
        envoy_result = registry.inspect(envoy)
        if not isinstance(envoy_result, dict) or envoy_result.get('Digest') != envoy.rsplit('@', 1)[1]:
            raise ResolverError('Envoy image does not match the chart pin')
        postgres_repo = 'docker.io/library/postgres'
        postgres = registry.inspect(postgres_repo + ':18')
        if not isinstance(postgres, dict):
            raise ResolverError('PostgreSQL registry response is invalid')
        policy = oce_candidate._git(repo, 'show', source_commit + ':.fullsend/policies/oce-install.yaml').stdout
        scenario = oce_candidate._git(repo, 'show', source_commit + ':scripts/sandbox-install.sh').stdout
        if not policy or not scenario or len(policy) > 1_000_000 or len(scenario) > 1_000_000:
            raise ResolverError('protected execution inputs are invalid')
        manifest = {'version': 1, 'source_commit': source_commit, 'oce_revision': controller_revision,
                    'controller_image': _image_ref(controller_repo, controller.get('Digest')),
                    'runtime_image': _image_ref(runtime_repo, runtime.get('Digest')),
                    'envoy_image': envoy, 'postgres_image': _image_ref(postgres_repo, postgres.get('Digest')),
                    'sandbox_image': oce_executor.SANDBOX_IMAGE,
                    'policy_sha256': hashlib.sha256(policy).hexdigest(),
                    'scenario_sha256': hashlib.sha256(scenario).hexdigest(),
                    'openshell_gateway_id': gateway['id'], 'openshell_version': gateway['version'],
                    'openshell_build': gateway['build']}
        return oce_manifest.validate(manifest)
    except (OSError, KeyError, TypeError, ValueError, oce_candidate.CandidateError, oce_manifest.ManifestError):
        raise ResolverError('immutable inputs could not be resolved') from None


class WorkerResolution:
    """Connect a claimed journal run to gateway creation and pinned inputs.

    The caller supplies the protected baseline and registry implementation.
    Physical cleanup remains the worker's responsibility after any failure.
    """
    def __init__(self, repo, source_commit, gateway, registry, *, agent_gateway):
        if not isinstance(repo, str) or not os.path.isabs(repo):
            raise ResolverError('protected repository path is required')
        try:
            oce_candidate._commit(repo, source_commit)
        except (ValueError, TypeError, oce_candidate.CandidateError):
            raise ResolverError('protected source revision is invalid') from None
        self.repo, self.source_commit = repo, source_commit
        self.gateway, self.registry, self.agent_gateway = gateway, registry, agent_gateway

    def resolve(self, grant, store, run_id, worker_id, generation):
        try:
            _, state = store.read()
            run = state['runs'][run_id]
            request = grant['request']
            if (state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation} or
                    run.get('grant') != grant or run.get('state') != 'preparing' or
                    run.get('interrupt') is not None or run.get('test_gateway') is not None or
                    not isinstance(request, dict) or set(request) != {'oce_channel'} or
                    not isinstance(request['oce_channel'], str) or not CHANNEL.fullmatch(request['oce_channel'])):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ResolverError('run is not owned or request is invalid') from None
        self.agent_gateway.ensure(store, run_id, worker_id, generation)
        gateway = self.gateway.begin(store, run_id, worker_id, generation)
        manifest = resolve(self.repo, self.source_commit, request['oce_channel'], gateway, self.registry)
        return manifest, self.repo


class Registry:
    def _run(self, args, data=None, cwd=None, timeout=90):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0'})
        try:
            proc = subprocess.run(args, cwd=cwd, input=data, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=env, timeout=timeout, check=False)
            if proc.returncode or len(proc.stdout) > 2_000_000:
                raise ResolverError('input resolution failed')
            return proc.stdout
        except (OSError, subprocess.TimeoutExpired):
            raise ResolverError('input resolution failed') from None

    def inspect(self, reference):
        if not isinstance(reference, str) or not re.fullmatch(r'[A-Za-z0-9._:/@-]+', reference):
            raise ResolverError('invalid registry reference')
        try:
            raw = self._run(['skopeo', 'inspect', '--override-os', 'linux', '--override-arch', 'amd64',
                             '--no-tags', 'docker://' + reference])
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError
            return result
        except (ValueError, TypeError):
            raise ResolverError('invalid registry response') from None

    def chart_envoy(self, revision):
        if not isinstance(revision, str) or not oce_manifest.SHA.fullmatch(revision):
            raise ResolverError('invalid OCE revision')
        with tempfile.TemporaryDirectory(prefix='oce-source-') as tmp:
            self._run(['git', 'init', '--quiet', tmp])
            self._run(['git', '-c', 'core.hooksPath=/dev/null', '-C', tmp, 'fetch', '--quiet', '--no-tags',
                       '--no-recurse-submodules', '--depth=1', OCE_SOURCE, revision], timeout=180)
            actual = self._run(['git', '-C', tmp, 'rev-parse', '--verify', 'FETCH_HEAD^{commit}']).decode('ascii').strip()
            if actual != revision:
                raise ResolverError('OCE source revision changed')
            chart = self._run(['git', '-C', tmp, 'show', revision + ':deploy/helm/openclaw-enterprise/values.yaml'])
            raw = self._run(['yq', '-r', '.channelEgress.image', '-'], data=chart)
            return raw.decode('utf-8').strip()
