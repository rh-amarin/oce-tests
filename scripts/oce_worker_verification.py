#!/usr/bin/env python3
"""Bind trusted verification observations to the currently fenced attempt.

All collaborators are protected runner code: post_install provisions an agent
and reads its OCE identities, submit_turn calls OCE directly, reader talks to the
recorded runtime gateway, and spoke is an endpoint-bound Kubernetes client.
This bridge does not provision those collaborators or authenticate a journal.
"""
import oce_agent_runtime
import oce_candidate
import oce_executor
import oce_manifest
import oce_verifier
import oce_verify_deployments


class VerificationAdapterError(ValueError):
    pass


class WorkerVerification:
    def __init__(self, store, run_id, worker_id, generation, installation, spoke, reader, post_install, submit_turn,
                 resolve_digests=oce_verify_deployments.resolve_manifest_digests):
        self.store, self.run_id, self.worker_id, self.generation = store, run_id, worker_id, generation
        self.installation = installation
        self.spoke, self.reader, self.post_install, self.submit_turn = spoke, reader, post_install, submit_turn
        self.resolve_digests = resolve_digests

    def _active(self, sha, manifest):
        try:
            _, state = self.store.read()
            if state['owner'] != {'run_id': self.run_id, 'worker_id': self.worker_id, 'generation': self.generation}:
                raise ValueError
            run = state['runs'][self.run_id]
            attempt = run['attempts'][-1]
            gateway = run['test_gateway']
            if (run['state'] != 'testing' or run.get('interrupt') is not None or attempt['status'] != 'reserved' or
                    attempt['candidate_sha'] != sha or run['manifest']['sha256'] != oce_manifest.identity(manifest) or
                    gateway['state'] != 'ready' or gateway['id'] != manifest['openshell_gateway_id'] or
                    gateway['cluster_id'] != self.spoke.cluster_id or gateway['id'] != self.reader.gateway_id or
                    self.installation.server != oce_executor.API or
                    attempt['credential']['state'] != 'active' or attempt['credential']['gateway_id'] != gateway['id'] or
                    not attempt['credential'].get('subject') or attempt['relay']['state'] != 'active' or
                    not attempt['relay'].get('namespace_uid')):
                raise ValueError
            return attempt['execution_id'], gateway
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise VerificationAdapterError('attempt is not actively fenced for verification') from None

    def verify(self, repo, sha, manifest):
        try:
            execution_id, gateway = self._active(sha, manifest)
            oce_candidate.source_identity(repo, manifest['source_commit'], sha)
            info = self.post_install(execution_id, manifest)
            if not isinstance(info, dict) or set(info) != {'agent_id', 'namespace_id', 'tenant'}:
                raise ValueError
            agent, namespace, tenant = info['agent_id'], info['namespace_id'], info['tenant']
            prefix = 'fs' + str(self.store.read()[1]['runs'][self.run_id]['grant']['issue_number'])
            if not oce_verify_deployments.PREFIX.fullmatch(prefix):
                raise ValueError
            deployments = {part: oce_verify_deployments.read_deployment(prefix, self.installation.kubeconfig, part)
                           for part in ('api', 'worker')}
            replicas = oce_verify_deployments.read_workloads(prefix, self.installation.kubeconfig, 'replicasets')
            pods = oce_verify_deployments.read_workloads(prefix, self.installation.kubeconfig, 'pods')
            controller_digests = self.resolve_digests(manifest['controller_image'])
            deployment = oce_verify_deployments.verify_running_pods(deployments, replicas, pods,
                                                                     manifest['controller_image'], controller_digests)
            if self._active(sha, manifest) != (execution_id, gateway):
                raise ValueError
            challenge = oce_verifier.verify_agent_turn(namespace, agent,
                lambda namespace_id, agent_id, prompt: self.submit_turn(execution_id, namespace_id, agent_id, prompt))
            if self._active(sha, manifest) != (execution_id, gateway):
                raise ValueError
            runtime_digests = self.resolve_digests(manifest['runtime_image'])
            runtime = oce_agent_runtime.SpokeRuntime(self.spoke).observe(manifest, gateway, tenant, agent, namespace,
                                                                        self.reader, runtime_digests)
            proof = oce_agent_runtime.combine(manifest, sha, deployment, challenge, runtime)
            if self._active(sha, manifest) != (execution_id, gateway):
                raise ValueError
            return proof
        except Exception:
            raise VerificationAdapterError('protected verification did not complete') from None
