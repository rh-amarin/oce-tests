#!/usr/bin/env python3
"""Verify OCE API and worker deployment image pins from the trusted runner.

This verifies deployment specifications and actual running controller image IDs.
It does not verify the external OpenShell agent runtime image or task success.
A multi-architecture index whose digest differs from the runtime image ID fails
closed until a trusted image-index resolution is available.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PIN = re.compile(r'^\S+@sha256:[0-9a-f]{64}$')
PREFIX = re.compile(r'^fs[0-9]{1,14}$')
MAX_BYTES = 2_000_000


class VerificationError(ValueError):
    pass


def verify(deployments, expected_image):
    if not isinstance(expected_image, str) or not PIN.fullmatch(expected_image):
        raise VerificationError('controller image is not pinned')
    if not isinstance(deployments, dict) or set(deployments) != {'api', 'worker'}:
        raise VerificationError('expected deployments are missing')
    for component, deployment in deployments.items():
        try:
            if deployment['metadata']['name'] != 'openclaw-enterprise-' + component:
                raise VerificationError('deployment identity mismatch')
            spec = deployment['spec']
            pod_spec = spec['template']['spec']
            containers = pod_spec.get('containers', []) + pod_spec.get('initContainers', [])
            matching = [x for x in containers if x.get('name') == component]
            if len(matching) != 1 or matching[0].get('image') != expected_image:
                raise VerificationError('deployment image does not match the pinned controller')
            replicas = spec.get('replicas', 1)
            status = deployment['status']
            generation = deployment['metadata']['generation']
            if (not isinstance(replicas, int) or isinstance(replicas, bool) or replicas < 1 or
                    not isinstance(generation, int) or isinstance(generation, bool) or
                    status.get('observedGeneration', -1) < generation or
                    status.get('updatedReplicas', 0) != replicas or
                    status.get('availableReplicas', 0) != replicas):
                raise VerificationError('deployment has not converged')
        except (KeyError, TypeError, AttributeError):
            raise VerificationError('deployment response is invalid') from None
    return {'result': 'pass', 'controller_image': expected_image}


def verify_running_pods(deployments, replica_sets, pods, expected_image):
    """Verify live pods owned through ReplicaSets by the two pinned deployments.

    Inputs must be complete, fresh Kubernetes API listings from the protected
    runner. A missing pod, stale rollout or unrecognized imageID fails closed.
    """
    verify(deployments, expected_image)
    if not isinstance(replica_sets, list) or not isinstance(pods, list):
        raise VerificationError('incomplete workload listing')
    digest = expected_image.rsplit('@', 1)[1]
    try:
        owners = {}
        for component, deployment in deployments.items():
            uid = deployment['metadata']['uid']
            if not isinstance(uid, str) or not uid or uid in owners:
                raise VerificationError('invalid deployment identity')
            owners[uid] = component
        replica_owners = {}
        for item in replica_sets:
            meta = item['metadata']
            refs = [r for r in meta.get('ownerReferences', []) if r.get('controller') is True and r.get('kind') == 'Deployment']
            if len(refs) == 1 and refs[0].get('uid') in owners:
                uid = meta['uid']
                if not isinstance(uid, str) or not uid or uid in replica_owners:
                    raise VerificationError('invalid ReplicaSet identity')
                replica_owners[uid] = owners[refs[0]['uid']]
        counts = {component: 0 for component in deployments}
        seen_pods = set()
        for pod in pods:
            meta = pod['metadata']
            refs = [r for r in meta.get('ownerReferences', []) if r.get('controller') is True and r.get('kind') == 'ReplicaSet']
            if len(refs) != 1 or refs[0].get('uid') not in replica_owners:
                continue
            component = replica_owners[refs[0]['uid']]
            uid = meta['uid']
            if not isinstance(uid, str) or not uid or uid in seen_pods or meta.get('deletionTimestamp'):
                raise VerificationError('pod identity or lifecycle is invalid')
            seen_pods.add(uid)
            status = pod['status']
            if status.get('phase') != 'Running':
                raise VerificationError('controller pod is not running')
            statuses = status.get('containerStatuses', []) + status.get('initContainerStatuses', [])
            matches = [item for item in statuses if item.get('name') == component]
            if len(matches) != 1 or matches[0].get('ready') is not True:
                raise VerificationError('controller container is not ready')
            image_id = matches[0].get('imageID')
            if not isinstance(image_id, str) or not (image_id == digest or image_id.endswith('@' + digest)):
                raise VerificationError('running controller image does not match the pin')
            counts[component] += 1
        for component, deployment in deployments.items():
            if counts[component] != deployment['spec'].get('replicas', 1):
                raise VerificationError('running pod count does not match deployment')
    except (KeyError, TypeError, AttributeError):
        raise VerificationError('workload response is invalid') from None
    return {'result': 'pass', 'controller_image': expected_image}


def read_workloads(prefix, kubeconfig, resource, run=subprocess.run):
    if resource not in ('replicasets', 'pods'):
        raise VerificationError('invalid workload resource')
    try:
        result = run(['kubectl', '--kubeconfig', kubeconfig, '-n', prefix + '-system',
                      'get', resource, '-o', 'json'], stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL, timeout=30, check=False)
        if result.returncode or len(result.stdout) > MAX_BYTES:
            raise VerificationError('could not read workloads')
        value = json.loads(result.stdout)
        if not isinstance(value, dict) or not isinstance(value.get('items'), list):
            raise VerificationError('invalid workload listing')
        return value['items']
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise VerificationError('could not read workloads') from None


def read_deployment(prefix, kubeconfig, component, run=subprocess.run):
    try:
        result = run(['kubectl', '--kubeconfig', kubeconfig, '-n', prefix + '-system',
                      'get', 'deployment', 'openclaw-enterprise-' + component, '-o', 'json'],
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=False)
        if result.returncode or len(result.stdout) > MAX_BYTES:
            raise VerificationError('could not read deployment')
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise VerificationError('could not read deployment') from None


def main():
    try:
        prefix, kubeconfig, run_dir = (os.environ[x] for x in ('OCE_PREFIX', 'KUBECONFIG', 'RUN_DIR'))
        if not PREFIX.fullmatch(prefix) or not kubeconfig or not Path(run_dir).is_absolute():
            raise VerificationError('runner configuration is invalid')
        with (Path(run_dir) / 'versions.json').open(encoding='utf-8') as stream:
            image = json.load(stream)['oce']['controller']
        deployments = {component: read_deployment(prefix, kubeconfig, component) for component in ('api', 'worker')}
        replica_sets = read_workloads(prefix, kubeconfig, 'replicasets')
        pods = read_workloads(prefix, kubeconfig, 'pods')
        verify_running_pods(deployments, replica_sets, pods, image)
    except (KeyError, OSError, ValueError, VerificationError):
        print('Deployment image verification failed.', file=sys.stderr)
        return 1
    print('OCE running controller image pins verified.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
