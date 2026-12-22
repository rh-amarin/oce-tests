#!/usr/bin/env python3
"""Verify OCE API and worker deployment image pins from the trusted runner.

This verifies the Kubernetes deployment specifications. It does not verify the
external OpenShell agent runtime image, a running imageID, or task success.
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
        verify(deployments, image)
    except (KeyError, OSError, ValueError, VerificationError):
        print('Deployment image verification failed.', file=sys.stderr)
        return 1
    print('OCE deployment image pins verified.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
