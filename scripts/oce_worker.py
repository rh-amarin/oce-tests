#!/usr/bin/env python3
"""One fenced worker's run lifecycle.

The caller supplies trusted service adapters. This module does not itself
implement GitHub, HyperShell or Kubernetes credentials, fencing, or evidence
attestation. Never run with model-supplied adapters or unprotected journal data.
"""
import oce_candidate
import oce_coordinator as journal


class WorkerError(RuntimeError):
    pass


def run(store, run_id, worker_id, adapters):
    """Claim and process a queued run; uncertain cleanup retains ownership.

    Adapters: authorized(grant), ensure_pr(grant),
    resolve(grant, store, run_id, worker_id, generation) ->
    (manifest, trusted_repo), execute(repo, sha, manifest, execution_id) ->
    completed|failed|inconclusive, verify(repo, sha, manifest) -> pass proof,
    credential_begin(store, run_id, worker_id, generation, execution_id, manifest),
    credential_end(store, run_id, worker_id, generation, execution_id),
    relay_begin(store, run_id, worker_id, generation, execution_id),
    relay_end(store, run_id, worker_id, generation, execution_id),
    cleanup(), gateway_end(store, run_id, worker_id, generation),
    repair(repo, sha, manifest) -> (repo, sha) or None,
    persist_candidate(store, run_id, worker_id, generation, repo, sha, manifest), and
    publish(journal_state, run_id). Credential adapters must reserve and
    reconcile through the journal. All adapters must be protected runner code.
    """
    def tx(operation, *args):
        return journal.transact(store, operation, *args)[1]

    def finalize_gateway(generation):
        try:
            _, current = store.read()
            gateway = current['runs'][run_id].get('test_gateway')
            if gateway is None or gateway.get('state') == 'removed':
                return True
            if adapters.gateway_end(store, run_id, worker_id, generation) is not True:
                return False
            _, confirmed = store.read()
            return confirmed['runs'][run_id]['test_gateway']['state'] == 'removed'
        except Exception:
            return False

    def finish_or_cleanup(generation, execution_id, outcome, proof=None):
        try:
            return tx(journal.finish_attempt, run_id, worker_id, generation, execution_id, outcome, proof)
        except Exception:
            # The journal may be unreachable after a side effect. Attempt physical
            # cleanup but keep the durable lock for later reconciliation.
            try:
                adapters.credential_end(store, run_id, worker_id, generation, execution_id)
            except Exception:
                pass
            try:
                adapters.cleanup()
            except Exception:
                pass
            try:
                adapters.relay_end(store, run_id, worker_id, generation, execution_id)
            except Exception:
                pass
            finalize_gateway(generation)
            raise

    def stop_after_cleanup(generation):
        try:
            state = tx(journal.interrupt, run_id, 'revoked')
            if state['runs'][run_id]['state'] == 'preparing':
                state = tx(journal.abort_preparation, run_id, worker_id, generation)
        except Exception:
            try:
                adapters.cleanup()
            except Exception:
                pass
            raise
        try:
            cleaned = adapters.cleanup() is True
        except Exception:
            cleaned = False
        cleaned = finalize_gateway(generation) and cleaned
        state = tx(journal.cleanup, run_id, worker_id, generation, cleaned)
        return {'state': state['runs'][run_id]['state']}

    state = tx(journal.claim, run_id, worker_id)
    generation = state['owner']['generation']
    grant = state['runs'][run_id]['grant']
    if adapters.authorized(grant) is not True:
        return stop_after_cleanup(generation)
    pr = adapters.ensure_pr(grant)
    if not isinstance(pr, dict):
        raise WorkerError('trusted PR lookup failed')
    state = tx(journal.record_pr, run_id, worker_id, generation, pr.get('number'), pr.get('branch'))
    if adapters.authorized(grant) is not True:
        return stop_after_cleanup(generation)
    try:
        manifest, repo = adapters.resolve(grant, store, run_id, worker_id, generation)
        oce_candidate._commit(repo, manifest['source_commit'])
        _, current = store.read()
        gateway = current['runs'][run_id].get('test_gateway') or {}
        if (gateway.get('state') != 'ready' or gateway.get('id') != manifest['openshell_gateway_id'] or
                gateway.get('version') != manifest['openshell_version'] or gateway.get('build') != manifest['openshell_build']):
            raise WorkerError('test gateway is not durably recorded')
        state = tx(journal.pin_manifest, run_id, worker_id, generation, manifest)
    except Exception:
        # A failed resolver cannot supply a compatible pair. Cleanup and publish
        # an inconclusive request-level result if that cleanup is confirmed.
        try:
            state = tx(journal.abort_preparation, run_id, worker_id, generation)
        except Exception:
            try:
                adapters.cleanup()
            except Exception:
                pass
            raise
        try:
            cleaned = adapters.cleanup() is True
        except Exception:
            cleaned = False
        cleaned = finalize_gateway(generation) and cleaned
        state = tx(journal.cleanup, run_id, worker_id, generation, cleaned)
        if not cleaned:
            return {'state': 'cleanup_blocked'}
        if adapters.authorized(grant) is not True:
            tx(journal.interrupt, run_id, 'revoked')
            return {'state': 'revoked'}
        adapters.publish(state, run_id)
        return {'state': 'publishing'}
    candidate_sha = manifest['source_commit']
    for ordinal in range(1, journal.MAX_ATTEMPTS + 1):
        if adapters.authorized(grant) is not True:
            return stop_after_cleanup(generation)
        execution_id = run_id + '-attempt-' + str(ordinal)
        tx(journal.reserve_attempt, run_id, worker_id, generation, execution_id, candidate_sha)
        try:
            if adapters.credential_begin(store, run_id, worker_id, generation, execution_id, manifest) is not True:
                raise WorkerError('credential is unavailable')
            _, before_execution = store.read()
            credential = before_execution['runs'][run_id]['attempts'][-1].get('credential') or {}
            if (credential.get('state') != 'active' or
                    credential.get('gateway_id') != manifest['openshell_gateway_id'] or
                    not credential.get('subject')):
                raise WorkerError('credential is not durably recorded')
            if adapters.relay_begin(store, run_id, worker_id, generation, execution_id) is not True:
                raise WorkerError('inference relay is unavailable')
            _, before_execution = store.read()
            relay = before_execution['runs'][run_id]['attempts'][-1].get('relay') or {}
            if relay.get('state') != 'active' or not relay.get('namespace_uid'):
                raise WorkerError('inference relay is not durably recorded')
            observation = adapters.execute(repo, candidate_sha, manifest, execution_id)
        except Exception:
            observation = 'inconclusive'
        if observation == 'completed':
            try:
                proof = adapters.verify(repo, candidate_sha, manifest)
                # Validate against the current journal before attempting a write.
                _, current = store.read()
                journal.finish_attempt(current, run_id, worker_id, generation, execution_id, 'pass', proof)
            except Exception:
                observation = 'inconclusive'
            else:
                state = finish_or_cleanup(generation, execution_id, 'pass', proof)
                observation = 'pass'
        if observation != 'pass':
            outcome = observation if observation in ('fail', 'inconclusive') else 'inconclusive'
            failure = None
            if outcome == 'fail':
                try:
                    detail = adapters.failure_for(execution_id)
                    if (isinstance(detail, dict) and set(detail) == {'failed_step'} and
                            isinstance(detail['failed_step'], str)):
                        # Validate before writing: only the fixed stage, never raw output.
                        _, current = store.read()
                        journal.finish_attempt(current, run_id, worker_id, generation, execution_id, 'fail', detail)
                        failure = detail
                except Exception:
                    failure = None
            state = finish_or_cleanup(generation, execution_id, outcome, failure)
        # Revoke the gateway credential, clean the install, and remove the
        # protected inference relay independently. Any uncertainty keeps the lock.
        cleaned = True
        try:
            _, after_execution = store.read()
            credential = after_execution['runs'][run_id]['attempts'][-1].get('credential')
            if credential is not None and credential.get('state') != 'revoked':
                if adapters.credential_end(store, run_id, worker_id, generation, execution_id) is not True:
                    raise WorkerError('credential revocation is uncertain')
                _, confirmed = store.read()
                if confirmed['runs'][run_id]['attempts'][-1]['credential']['state'] != 'revoked':
                    raise WorkerError('credential revocation is not durably recorded')
        except Exception:
            cleaned = False
        try:
            if adapters.cleanup() is not True:
                cleaned = False
        except Exception:
            cleaned = False
        try:
            _, after_cleanup = store.read()
            relay = after_cleanup['runs'][run_id]['attempts'][-1].get('relay')
            if relay is not None and relay.get('state') != 'removed':
                if adapters.relay_end(store, run_id, worker_id, generation, execution_id) is not True:
                    raise WorkerError('relay cleanup is uncertain')
                _, confirmed = store.read()
                if confirmed['runs'][run_id]['attempts'][-1]['relay']['state'] != 'removed':
                    raise WorkerError('relay cleanup is not durably recorded')
        except Exception:
            cleaned = False
        if not cleaned:
            tx(journal.cleanup, run_id, worker_id, generation, False)
            return {'state': 'cleanup_blocked'}
        if observation != 'fail' or ordinal == journal.MAX_ATTEMPTS:
            if not finalize_gateway(generation):
                tx(journal.cleanup, run_id, worker_id, generation, False)
                return {'state': 'cleanup_blocked'}
            state = tx(journal.cleanup, run_id, worker_id, generation, True)
            if adapters.authorized(grant) is not True:
                tx(journal.interrupt, run_id, 'revoked')
                return {'state': 'revoked'}
            adapters.publish(state, run_id)
            return {'state': 'publishing'}
        state = tx(journal.cleanup, run_id, worker_id, generation, True, True)
        if adapters.authorized(grant) is not True:
            return stop_after_cleanup(generation)
        try:
            repair = adapters.repair(repo, candidate_sha, manifest)
            if repair is None:
                raise WorkerError('no repair was proposed')
            next_repo, next_sha = repair
            # Compare every cumulative candidate to the protected run baseline.
            oce_candidate.validate_candidate(next_repo, manifest['source_commit'], next_sha)
            if adapters.persist_candidate(store, run_id, worker_id, generation, next_repo, next_sha, manifest) is not True:
                raise WorkerError('candidate ref is unavailable')
            _, confirmed = store.read()
            durable = (confirmed['runs'][run_id].get('candidates') or {}).get(str(ordinal + 1)) or {}
            if durable.get('state') != 'ready' or durable.get('candidate_sha') != next_sha:
                raise WorkerError('candidate ref is not durably recorded')
        except Exception:
            state = tx(journal.abort_preparation, run_id, worker_id, generation)
            if not finalize_gateway(generation):
                tx(journal.cleanup, run_id, worker_id, generation, False)
                return {'state': 'cleanup_blocked'}
            state = tx(journal.cleanup, run_id, worker_id, generation, True)
            if adapters.authorized(grant) is not True:
                tx(journal.interrupt, run_id, 'revoked')
                return {'state': 'revoked'}
            adapters.publish(state, run_id)
            return {'state': 'publishing'}
        repo, candidate_sha = next_repo, next_sha
    raise WorkerError('attempt loop failed to terminate')
