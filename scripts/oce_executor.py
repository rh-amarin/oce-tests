#!/usr/bin/env python3
"""Deterministic candidate execution on an isolated OpenShell gateway.

The caller must hold a durable fenced reservation, provision a dedicated test
execution gateway/provider, and verify the OCE agent independently afterward.
Installer success here is not a compatibility PASS. Never use the shared
`oce-tests` Fullsend-agent gateway for this cluster-credential-bearing sandbox.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

import oce_manifest
import oce_grpc_exec

IMAGE = re.compile(r'^\S+@sha256:[0-9a-f]{64}$')
NAME = re.compile(r'^oce-attempt-[a-z0-9-]{1,48}$')
CHANNEL = re.compile(r'^[a-z0-9][a-z0-9._-]{0,31}$')
PREFIX = re.compile(r'^fs[0-9]{1,14}$')
API = 'https://c111-e.us-east.containers.cloud.ibm.com:31195'
SANDBOX_IMAGE = 'quay.io/amarin/hypershell-oce@sha256:d860fd1d5818925db0c80f9d95156fd25c0e2bd2622b332dd36af155ee250121'


class ExecutionError(RuntimeError):
    pass


class CleanupUncertain(ExecutionError):
    pass


def _image(value):
    if not isinstance(value, str) or not IMAGE.fullmatch(value):
        raise ExecutionError('input image is not digest pinned')
    return value


def run_attempt(client, *, gateway, name, candidate, installer_sha256, manifest, inputs, policy, environment):
    """Run one installer process. The trusted caller owns the attempt budget.

    client supplies list_names, create, upload, exec and delete. Each list must
    be complete and errors must raise. Environment contains only non-secret,
    already resolved inputs. Unknown cleanup blocks all subsequent work.
    """
    if not isinstance(gateway, str) or not gateway or gateway == 'oce-tests':
        raise ExecutionError('a separate test execution gateway is required')
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ExecutionError('invalid sandbox identity')
    if not isinstance(installer_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', installer_sha256):
        raise ExecutionError('expected installer digest is invalid')
    candidate, inputs, policy = Path(candidate), Path(inputs), Path(policy)
    if not candidate.is_absolute() or not inputs.is_absolute() or not policy.is_absolute():
        raise ExecutionError('absolute runner-owned paths are required')
    if not (candidate / 'install-oce.sh').is_file() or not (candidate / 'scripts/sandbox-install.sh').is_file():
        raise ExecutionError('candidate checkout is incomplete')
    if not all((inputs / item).is_file() and not (inputs / item).is_symlink() for item in ('gateway.json', 'oidc.json', 'callback-ca.pem')):
        raise ExecutionError('sandbox inputs are incomplete')
    if not policy.is_file() or policy.is_symlink():
        raise ExecutionError('sandbox policy is missing')
    required = {'OCE_PREFIX', 'OCE_GATEWAY_IP', 'OCE_CHANNEL', 'OCE_CONTROLLER_IMAGE',
                'OCE_RUNTIME_IMAGE', 'ENVOY_IMAGE', 'POSTGRES_IMAGE'}
    optional = {'KEYCLOAK_URL', 'KEYCLOAK_REALM', 'OCE_INFERENCE_PROXY_HOST'}
    if not isinstance(environment, dict) or not required <= set(environment) or set(environment) - required - optional:
        raise ExecutionError('sandbox environment contract mismatch')
    relay_host = environment.get('OCE_INFERENCE_PROXY_HOST', '')
    if relay_host and (not isinstance(relay_host, str) or not re.fullmatch(r'oce-relay-[0-9a-f]{16}\.[a-z0-9.-]{1,200}', relay_host) or '..' in relay_host):
        raise ExecutionError('invalid inference relay host')
    url = environment.get('KEYCLOAK_URL', '')
    realm = environment.get('KEYCLOAK_REALM', '')
    if not isinstance(url, str) or not isinstance(realm, str) or any(c in url for c in '\r\n'):
        raise ExecutionError('invalid OIDC configuration')
    if url:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ExecutionError('invalid OIDC configuration')
    if realm and not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', realm):
        raise ExecutionError('invalid OIDC configuration')
    try:
        if not PREFIX.fullmatch(environment['OCE_PREFIX']) or not CHANNEL.fullmatch(environment['OCE_CHANNEL']):
            raise ValueError
        ipaddress.IPv4Address(environment['OCE_GATEWAY_IP'])
    except (TypeError, ValueError):
        raise ExecutionError('sandbox environment contains an invalid value') from None
    try:
        resolved = oce_manifest.validate(manifest)
        manifest_sha256 = oce_manifest.identity(resolved)
    except oce_manifest.ManifestError as exc:
        raise ExecutionError('input manifest is invalid') from exc
    mappings = {'OCE_CONTROLLER_IMAGE': 'controller_image', 'OCE_RUNTIME_IMAGE': 'runtime_image',
                'ENVOY_IMAGE': 'envoy_image', 'POSTGRES_IMAGE': 'postgres_image'}
    for key, field in mappings.items():
        if _image(environment[key]) != resolved[field]:
            raise ExecutionError('sandbox image does not match the pinned manifest')
    if resolved['sandbox_image'] != SANDBOX_IMAGE:
        raise ExecutionError('sandbox image does not match the pinned manifest')
    if policy.stat().st_size > 1_000_000 or hashlib.sha256(policy.read_bytes()).hexdigest() != resolved['policy_sha256']:
        raise ExecutionError('sandbox policy does not match the pinned manifest')
    # Snapshot excludes Git metadata and refuses symlinks: upload never follows
    # an agent-controlled link out of the verified candidate checkout.
    with tempfile.TemporaryDirectory(prefix='oce-upload-') as tmp:
        stage = Path(tmp) / 'source'
        shutil.copytree(candidate, stage, symlinks=True, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        for root, dirs, files in os.walk(stage, followlinks=False):
            if any((Path(root) / item).is_symlink() for item in dirs + files):
                raise ExecutionError('sandbox source contains a symlink')
        digest = hashlib.sha256((stage / 'install-oce.sh').read_bytes()).hexdigest()
        if digest != installer_sha256:
            raise ExecutionError('installer bytes do not match the reserved candidate')
        scenario = stage / 'scripts/sandbox-install.sh'
        if scenario.stat().st_size > 1_000_000 or hashlib.sha256(scenario.read_bytes()).hexdigest() != resolved['scenario_sha256']:
            raise ExecutionError('sandbox entrypoint does not match the pinned manifest')
        input_stage = Path(tmp) / 'input'
        input_stage.mkdir(mode=0o700)
        for item in ('gateway.json', 'oidc.json', 'callback-ca.pem'):
            if (inputs / item).stat().st_size > 100_000:
                raise ExecutionError('sandbox input exceeds size limit')
            shutil.copyfile(inputs / item, input_stage / item)
        try:
            existing = client.list_names(gateway)
        except Exception:
            raise ExecutionError('could not establish sandbox absence') from None
        if not isinstance(existing, set) or name in existing:
            raise ExecutionError('sandbox name already exists or cannot be verified')
        try:
            client.create(gateway, name, SANDBOX_IMAGE, str(policy), 'oce-test-kube')
        except Exception:
            # Create may have reached the gateway. Do not retry or release the
            # durable reservation until a trusted reconciler establishes state.
            raise CleanupUncertain('sandbox creation outcome requires reconciliation') from None
        try:
            client.upload(gateway, name, str(stage), '/sandbox/oce-workspace')
            client.upload(gateway, name, str(input_stage), '/tmp/oce-input')
            env = dict(environment, OCE_TEST_API_URL=API, FULLSEND_OUTPUT_DIR='/tmp/oce-output',
                       GOPATH='/sandbox/go', GOCACHE='/sandbox/.cache/go-build')
            # `exec` runs a fixed trusted command directly, without an LLM.
            # The installer controls neither the expected digest nor the runner.
            code = ('set -eu; actual=$(sha256sum install-oce.sh); '
                    'test "${actual%% *}" = "$1"; exec bash scripts/sandbox-install.sh')
            status = client.exec(gateway, name, '/sandbox/oce-workspace', env,
                                 ['/bin/sh', '-c', code, 'oce-verify', digest])
            # CLI exit 1 can mean either a remote test failure or transport
            # failure. Until independently distinguished, it is inconclusive.
            if isinstance(status, oce_grpc_exec.ExecExit):
                outcome = 'installer_completed' if status.code == 0 else 'installer_failed'
            elif type(status) is int and status == 0:
                outcome = 'installer_completed'
            else:
                raise ExecutionError('installer execution outcome is inconclusive')
        except ExecutionError:
            raise
        except Exception:
            raise ExecutionError('sandbox execution failed') from None
        finally:
            try:
                client.delete(gateway, name)
                remaining = client.list_names(gateway)
                if not isinstance(remaining, set) or name in remaining:
                    raise CleanupUncertain('sandbox cleanup could not be verified')
            except Exception:
                raise CleanupUncertain('sandbox cleanup could not be verified') from None
        result = {'result': outcome, 'installer_sha256': digest, 'manifest_sha256': manifest_sha256, 'sandbox': name}
        if outcome == 'installer_failed' and isinstance(status, oce_grpc_exec.ExecExit) and status.failed_step:
            result['failed_step'] = status.failed_step
        return result


class OpenShellClient:
    """Minimal CLI adapter. Outputs are suppressed except bounded JSON listings."""
    def __init__(self, binary='openshell', rpc_exec=None):
        self.binary = binary
        self.rpc_exec = rpc_exec

    def _command(self, gateway, *args, timeout=120, collect=False, allow_failure=False):
        env = os.environ.copy()
        for key in ('OPENSHELL_GATEWAY', 'OPENSHELL_GATEWAY_ENDPOINT', 'OPENSHELL_GATEWAY_INSECURE', 'OPENSHELL_WORKSPACE'):
            env.pop(key, None)
        try:
            result = subprocess.run([self.binary, '-g', gateway, '--workspace', 'default', *args], env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if collect else subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise ExecutionError('OpenShell request failed') from None
        if result.returncode and not allow_failure:
            raise ExecutionError('OpenShell request failed')
        return result

    def list_names(self, gateway):
        names, token, seen = set(), '', set()
        while True:
            args = ['sandbox', 'list', '--output', 'json', '--page-size', '100']
            if token:
                args += ['--page-token', token]
            raw = self._command(gateway, *args, collect=True).stdout
            if len(raw) > 2_000_000:
                raise ExecutionError('sandbox listing exceeds limit')
            try:
                payload = json.loads(raw)
                rows, next_token = payload['sandboxes'], payload['next_page_token']
                if not isinstance(rows, list) or not isinstance(next_token, str):
                    raise ValueError
                for row in rows:
                    if not isinstance(row, dict) or not isinstance(row.get('name'), str):
                        raise ValueError
                    names.add(row['name'])
            except (ValueError, KeyError, TypeError):
                raise ExecutionError('sandbox listing is invalid') from None
            if not next_token:
                return names
            if next_token in seen or len(seen) >= 1000:
                raise ExecutionError('sandbox pagination did not converge')
            seen.add(next_token)
            token = next_token

    def create(self, gateway, name, image, policy, provider):
        self._command(gateway, 'sandbox', 'create', '--name', name, '--from', image, '--policy', policy,
                      '--provider', provider, '--no-auto-providers', '--no-tty', '--detach', '--', '/bin/sleep', '7200', timeout=900)

    def upload(self, gateway, name, source, destination):
        self._command(gateway, 'sandbox', 'upload', '--no-git-ignore', name, source, destination, timeout=300)

    def exec(self, gateway, name, workdir, environment, command):
        if self.rpc_exec is not None:
            return self.rpc_exec.exec(gateway, name, workdir, environment, command)
        args = ['sandbox', 'exec', '--no-login-shell', '--no-tty', '--workdir', workdir, '--timeout', '2700']
        for key, value in sorted(environment.items()):
            args += ['--env', key + '=' + value]
        args += [name, '--', *command]
        return self._command(gateway, *args, timeout=2760, allow_failure=True).returncode

    def delete(self, gateway, name):
        self._command(gateway, 'sandbox', 'delete', name, timeout=120)
