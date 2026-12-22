#!/usr/bin/env python3
import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_verify_deployments as v

IMAGE = 'example.invalid/controller@sha256:' + 'a' * 64


def deployment(component):
    return {'metadata': {'name': 'openclaw-enterprise-' + component, 'generation': 2},
            'spec': {'replicas': 1, 'template': {'spec': {'containers': [{'name': component, 'image': IMAGE}]}}},
            'status': {'observedGeneration': 2, 'updatedReplicas': 1, 'availableReplicas': 1}}


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.items = {x: deployment(x) for x in ('api', 'worker')}

    def test_pinned_converged_deployments_pass(self):
        self.assertEqual(v.verify(self.items, IMAGE)['result'], 'pass')

    def test_mismatch_and_unpinned_image_fail(self):
        bad = copy.deepcopy(self.items)
        bad['worker']['spec']['template']['spec']['containers'][0]['image'] = 'example.invalid/controller:latest'
        with self.assertRaises(v.VerificationError):
            v.verify(bad, IMAGE)
        with self.assertRaises(v.VerificationError):
            v.verify(self.items, 'example.invalid/controller:latest')

    def test_unready_or_stale_deployment_fails(self):
        for field in ('observedGeneration', 'updatedReplicas', 'availableReplicas'):
            bad = copy.deepcopy(self.items)
            bad['api']['status'][field] = 0
            with self.subTest(field=field), self.assertRaises(v.VerificationError):
                v.verify(bad, IMAGE)

    def test_worker_may_be_a_restartable_init_container(self):
        pod = self.items['worker']['spec']['template']['spec']
        pod['initContainers'] = pod.pop('containers')
        pod['containers'] = [{'name': 'helper', 'image': 'helper'}]
        self.assertEqual(v.verify(self.items, IMAGE)['result'], 'pass')

    def test_wrong_deployment_or_missing_container_fails(self):
        bad = copy.deepcopy(self.items)
        bad['api']['metadata']['name'] = 'other'
        with self.assertRaises(v.VerificationError):
            v.verify(bad, IMAGE)
        bad = copy.deepcopy(self.items)
        bad['api']['spec']['template']['spec']['containers'] = []
        with self.assertRaises(v.VerificationError):
            v.verify(bad, IMAGE)


if __name__ == '__main__':
    unittest.main()
