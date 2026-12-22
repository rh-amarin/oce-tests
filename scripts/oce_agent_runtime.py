#!/usr/bin/env python3
"""Independently bind an OCE agent to its actual OpenShell sandbox pod image.

Inputs must come from authenticated OCE, OpenShell and spoke-cluster reads.
This component does not obtain credentials, provision resources or fence a worker.
"""
import hashlib
import json
import re

import oce_manifest
import oce_grpc_exec

IDENTITY = re.compile(r'^[A-Za-z0-9._:-]{1,256}$')
WORKSPACE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,17}[a-z0-9])?$')
GATEWAY_NS = re.compile(r'^openshell-[0-9a-f]{16}$')
DNS_NAME = re.compile(r'^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$')
UID = re.compile(r'^[A-Za-z0-9-]{1,100}$')
DIGEST = re.compile(r'^sha256:[0-9a-f]{64}$')


RUNTIME_NS = re.compile(r'^openshell-[0-9a-f]{16}-[a-z0-9](?:[a-z0-9-]{0,17}[a-z0-9])?$')


def valid_proof(evidence):
    if not isinstance(evidence, dict):
        return False
    for key in ('agent_id', 'namespace_id', 'agent_run_id', 'runtime_sandbox_id'):
        if not isinstance(evidence.get(key), str) or not IDENTITY.fullmatch(evidence[key]):
            return False
    return (isinstance(evidence.get('runtime_pod_uid'), str) and UID.fullmatch(evidence['runtime_pod_uid']) is not None and
            isinstance(evidence.get('runtime_namespace'), str) and RUNTIME_NS.fullmatch(evidence['runtime_namespace']) is not None and
            isinstance(evidence.get('runtime_image_id'), str) and DIGEST.fullmatch(evidence['runtime_image_id']) is not None and
            isinstance(evidence.get('challenge_sha256'), str) and oce_manifest.HEX256.fullmatch(evidence['challenge_sha256']) is not None)


class RuntimeError(ValueError):
    pass


def _identity(manifest, gateway, tenant, agent_id, namespace_id, sandbox):
    try:
        resolved = oce_manifest.validate(manifest)
        if (not isinstance(agent_id, str) or not IDENTITY.fullmatch(agent_id) or
                not isinstance(namespace_id, str) or not IDENTITY.fullmatch(namespace_id) or
                not isinstance(gateway, dict) or gateway.get('state') != 'ready' or
                gateway.get('id') != resolved['openshell_gateway_id'] or
                not isinstance(gateway.get('namespace'), str) or not GATEWAY_NS.fullmatch(gateway['namespace'])):
            raise ValueError
        metadata = tenant['metadata']
        workspace = metadata['name']
        if (not isinstance(workspace, str) or not WORKSPACE.fullmatch(workspace) or
                not isinstance(metadata.get('uid'), str) or not UID.fullmatch(metadata['uid']) or
                metadata.get('deletionTimestamp') or
                (metadata.get('labels') or {}).get('openclaw.dev/namespace') != namespace_id):
            raise ValueError
        expected_name = 'oc-' + hashlib.sha256(agent_id.encode('utf-8')).hexdigest()[:16]
        meta = sandbox['metadata']
        status = sandbox['status']
        pod_name = status.get('agentPod', status.get('agent_pod'))
        sandbox_id = meta.get('id')
        if (meta.get('name') != expected_name or not isinstance(sandbox_id, str) or not IDENTITY.fullmatch(sandbox_id) or
                meta.get('deletionTime') or meta.get('deletion_time') or
                (meta.get('annotations') or {}).get('openclaw.dev/agent-id') != agent_id or
                (meta.get('annotations') or {}).get('openclaw.dev/namespace-id') != namespace_id or
                status.get('phase') not in ('SANDBOX_PHASE_READY', 2) or
                not isinstance(pod_name, str) or not DNS_NAME.fullmatch(pod_name) or
                sandbox['spec']['template']['image'] != resolved['runtime_image']):
            raise ValueError
        namespace = gateway['namespace'] + '-' + workspace
        if len(namespace) > 63:
            raise ValueError
        return resolved, workspace, namespace, expected_name, sandbox_id, pod_name
    except (KeyError, AttributeError, TypeError, ValueError, oce_manifest.ManifestError):
        raise RuntimeError('agent sandbox identity is invalid') from None


def verify(manifest, gateway, tenant, agent_id, namespace_id, sandbox, sandbox_resource, pod, allowed_digests):
    resolved, _, namespace, name, sandbox_id, pod_name = _identity(
        manifest, gateway, tenant, agent_id, namespace_id, sandbox)
    root_digest = resolved['runtime_image'].rsplit('@', 1)[1]
    if (not isinstance(allowed_digests, set) or root_digest not in allowed_digests or
            any(not isinstance(item, str) or not DIGEST.fullmatch(item) for item in allowed_digests)):
        raise RuntimeError('trusted runtime digest set is invalid')
    try:
        meta = sandbox_resource['metadata']
        resource_uid = meta['uid']
        if (sandbox_resource.get('kind') != 'Sandbox' or
                not str(sandbox_resource.get('apiVersion', '')).startswith('agents.x-k8s.io/') or
                meta.get('name') != name or meta.get('namespace') != namespace or meta.get('deletionTimestamp') or
                not isinstance(resource_uid, str) or not UID.fullmatch(resource_uid)):
            raise ValueError
        pod_meta = pod['metadata']
        pod_uid = pod_meta['uid']
        refs = [item for item in pod_meta.get('ownerReferences', [])
                if item.get('controller') is True and item.get('kind') == 'Sandbox']
        if (pod_meta.get('name') != pod_name or pod_meta.get('namespace') != namespace or pod_meta.get('deletionTimestamp') or
                not isinstance(pod_uid, str) or not UID.fullmatch(pod_uid) or len(refs) != 1 or
                refs[0].get('name') != name or refs[0].get('uid') != resource_uid or
                not (pod_meta.get('labels') or {}).get('agents.x-k8s.io/sandbox-name-hash')):
            raise ValueError
        status = pod['status']
        if (status.get('phase') != 'Running' or not any(item.get('type') == 'Ready' and item.get('status') == 'True'
                                                        for item in status.get('conditions', []))):
            raise ValueError
        containers = pod['spec']['containers']
        if not isinstance(containers, list):
            raise ValueError
        targets = [item for item in containers if item.get('image') == resolved['runtime_image']]
        if len(targets) != 1 or not isinstance(targets[0].get('name'), str):
            raise ValueError
        statuses = [item for item in status.get('containerStatuses', []) if item.get('name') == targets[0]['name']]
        if (len(statuses) != 1 or statuses[0].get('ready') is not True or
                not isinstance((statuses[0].get('state') or {}).get('running'), dict)):
            raise ValueError
        image_id = statuses[0].get('imageID')
        if not isinstance(image_id, str):
            raise ValueError
        actual = next((digest for digest in allowed_digests if image_id == digest or image_id.endswith('@' + digest)), None)
        if actual is None:
            raise ValueError
        return {'result': 'pass', 'agent_id': agent_id, 'namespace_id': namespace_id,
                'runtime_image': resolved['runtime_image'], 'runtime_image_id': actual,
                'runtime_pod_uid': pod_uid, 'runtime_sandbox_id': sandbox_id, 'runtime_namespace': namespace}
    except (KeyError, AttributeError, TypeError, ValueError):
        raise RuntimeError('running agent image could not be verified') from None


class GrpcSandboxRead:
    """Read an agent Sandbox from the authenticated disposable gateway."""
    def __init__(self, gateway_name, gateway_info, token_supplier, binary='grpcurl'):
        if (not isinstance(gateway_info, dict) or gateway_info.get('ready') is not True or
                not isinstance(gateway_info.get('id'), str) or not IDENTITY.fullmatch(gateway_info['id'])):
            raise RuntimeError('trusted runtime gateway is required')
        self.gateway_id, self.gateway_name = gateway_info['id'], gateway_name
        try:
            self.client = oce_grpc_exec.GrpcExec(gateway_name, gateway_info['gateway_endpoint'], token_supplier,
                                                  binary=binary, timeout=30)
        except (KeyError, oce_grpc_exec.ExecStreamError):
            raise RuntimeError('trusted runtime gateway is required') from None

    def get(self, workspace, agent_id):
        if not isinstance(agent_id, str) or not IDENTITY.fullmatch(agent_id):
            raise RuntimeError('invalid agent identity')
        name = 'oc-' + hashlib.sha256(agent_id.encode('utf-8')).hexdigest()[:16]
        try:
            return self.client.get_sandbox(self.gateway_name, workspace, name)
        except oce_grpc_exec.ExecStreamError:
            raise RuntimeError('gateway sandbox evidence is unavailable') from None


class SpokeRuntime:
    """Read the exact Sandbox CR and Pod through an endpoint-bound spoke client."""
    def __init__(self, spoke):
        self.spoke = spoke

    def observe(self, manifest, gateway, tenant, agent_id, namespace_id, reader, allowed_digests):
        try:
            workspace = tenant['metadata']['name']
            if (not isinstance(workspace, str) or not WORKSPACE.fullmatch(workspace) or
                    reader.gateway_id != gateway.get('id')):
                raise ValueError
            sandbox = reader.get(workspace, agent_id)
        except (KeyError, AttributeError, TypeError, ValueError):
            raise RuntimeError('gateway sandbox evidence is unavailable') from None
        return self.verify(manifest, gateway, tenant, agent_id, namespace_id, sandbox, allowed_digests)

    def verify(self, manifest, gateway, tenant, agent_id, namespace_id, sandbox, allowed_digests):
        _, _, namespace, name, _, pod_name = _identity(manifest, gateway, tenant, agent_id, namespace_id, sandbox)
        if gateway.get('cluster_id') != getattr(self.spoke, 'cluster_id', None):
            raise RuntimeError('gateway is not bound to the spoke')
        try:
            resource = json.loads(self.spoke._run('-n', namespace, 'get', 'sandbox.agents.x-k8s.io', name, '-o', 'json'))
            pod = json.loads(self.spoke._run('-n', namespace, 'get', 'pod', pod_name, '-o', 'json'))
        except (ValueError, OSError):
            raise RuntimeError('spoke runtime evidence is unavailable') from None
        return verify(manifest, gateway, tenant, agent_id, namespace_id, sandbox, resource, pod, allowed_digests)


def combine(manifest, candidate_sha, deployment, challenge, runtime):
    """Bind independent deployment, agent-turn and runtime observations."""
    try:
        inputs = oce_manifest.validate(manifest)
        if (not isinstance(candidate_sha, str) or not oce_manifest.SHA.fullmatch(candidate_sha) or
                not isinstance(deployment, dict) or deployment.get('result') != 'pass' or
                deployment.get('controller_image') != inputs['controller_image'] or deployment.get('running_pods_verified') is not True or
                not isinstance(challenge, dict) or challenge.get('result') != 'pass' or
                not isinstance(runtime, dict) or runtime.get('result') != 'pass' or
                runtime.get('runtime_image') != inputs['runtime_image'] or
                runtime.get('agent_id') != challenge.get('agent_id') or
                runtime.get('namespace_id') != challenge.get('namespace_id')):
            raise ValueError
        evidence = {'candidate_sha': candidate_sha, 'manifest_sha256': oce_manifest.identity(inputs),
                'agent_run_id': challenge['run_id'], 'challenge_sha256': challenge['challenge_sha256'],
                'agent_id': challenge['agent_id'], 'namespace_id': challenge['namespace_id'],
                'controller_image': inputs['controller_image'], 'runtime_image': inputs['runtime_image'],
                'runtime_image_id': runtime['runtime_image_id'], 'runtime_pod_uid': runtime['runtime_pod_uid'],
                'runtime_sandbox_id': runtime['runtime_sandbox_id'], 'runtime_namespace': runtime['runtime_namespace'],
                'openshell_version': inputs['openshell_version'], 'openshell_build': inputs['openshell_build']}
        if not valid_proof(evidence):
            raise ValueError
        return evidence
    except (KeyError, TypeError, ValueError, oce_manifest.ManifestError):
        raise RuntimeError('runtime observations do not match') from None
