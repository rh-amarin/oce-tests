#!/usr/bin/env python3
import copy
import hashlib
import json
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


class RunningPodTests(unittest.TestCase):
    def setUp(self):
        self.deployments = {x: deployment(x) for x in ('api', 'worker')}
        self.replica_sets, self.pods = [], []
        for component in ('api', 'worker'):
            self.deployments[component]['metadata']['uid'] = 'deployment-' + component
            self.replica_sets.append({'metadata': {'uid': 'rs-' + component, 'ownerReferences': [
                {'uid': 'deployment-' + component, 'kind': 'Deployment', 'controller': True}]}})
            self.pods.append({'metadata': {'uid': 'pod-' + component, 'ownerReferences': [
                {'uid': 'rs-' + component, 'kind': 'ReplicaSet', 'controller': True}]},
                'status': {'phase': 'Running', 'containerStatuses': [{'name': component, 'ready': True,
                    'imageID': 'docker-pullable://' + IMAGE}]}})

    def test_running_pinned_images_pass(self):
        verified = v.verify_running_pods(self.deployments, self.replica_sets, self.pods, IMAGE)
        self.assertEqual(verified['result'], 'pass')
        self.assertIs(verified['running_pods_verified'], True)
        self.assertNotIn('running_pods_verified', v.verify(self.deployments, IMAGE))

    def test_wrong_actual_image_fails_even_when_deployment_spec_matches(self):
        self.pods[0]['status']['containerStatuses'][0]['imageID'] = 'sha256:' + 'b' * 64
        with self.assertRaises(v.VerificationError):
            v.verify_running_pods(self.deployments, self.replica_sets, self.pods, IMAGE)

    def test_missing_or_unready_pod_fails(self):
        with self.assertRaises(v.VerificationError):
            v.verify_running_pods(self.deployments, self.replica_sets, self.pods[:1], IMAGE)
        self.pods[1]['status']['containerStatuses'][0]['ready'] = False
        with self.assertRaises(v.VerificationError):
            v.verify_running_pods(self.deployments, self.replica_sets, self.pods, IMAGE)

    def test_pod_from_unrelated_replicaset_cannot_supply_proof(self):
        self.pods[0]['metadata']['ownerReferences'][0]['uid'] = 'unrelated'
        with self.assertRaises(v.VerificationError):
            v.verify_running_pods(self.deployments, self.replica_sets, self.pods, IMAGE)


class ManifestDigestTests(unittest.TestCase):
    def test_pinned_index_authorizes_only_its_linux_platform_manifests(self):
        child = 'sha256:' + 'b' * 64
        raw = json.dumps({'mediaType': 'application/vnd.oci.image.index.v1+json',
                          'manifests': [{'digest': child, 'platform': {'os': 'linux', 'architecture': 'amd64'}},
                                        {'digest': 'sha256:' + 'c' * 64, 'platform': {'os': 'unknown', 'architecture': 'unknown'}}]},
                         separators=(',', ':')).encode()
        image = 'example.invalid/controller@sha256:' + hashlib.sha256(raw).hexdigest()
        self.assertEqual(v.manifest_digests(image, raw), {image.rsplit('@', 1)[1], child})
        with self.assertRaises(v.VerificationError):
            v.manifest_digests(image, raw + b' ')

    def test_unrelated_child_digest_does_not_verify_a_running_pod(self):
        t = RunningPodTests()
        t.setUp()
        t.pods[0]['status']['containerStatuses'][0]['imageID'] = 'sha256:' + 'b' * 64
        with self.assertRaises(v.VerificationError):
            v.verify_running_pods(t.deployments, t.replica_sets, t.pods, IMAGE, {'sha256:' + 'a' * 64})
        self.assertEqual(v.verify_running_pods(t.deployments, t.replica_sets, t.pods, IMAGE,
                         {'sha256:' + 'a' * 64, 'sha256:' + 'b' * 64})['result'], 'pass')


if __name__ == '__main__':
    unittest.main()
