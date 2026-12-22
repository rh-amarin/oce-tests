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

    Adapters: authorized(grant), ensure_pr(grant), resolve(grant) ->
    (manifest, trusted_repo), execute(repo, sha, manifest, execution_id) ->
    completed|failed|inconclusive, verify(repo, sha, manifest) -> pass proof,
    cleanup(), repair(repo, sha, manifest) -> (repo, sha) or None, and
    publish(journal_state, run_id). All adapters must be protected runner code.
    """
    def tx(operation, *args):
        return journal.transact(store, operation, *args)[1]

    def finish_or_cleanup(generation, execution_id, outcome, proof=None):
        try:
            return tx(journal.finish_attempt, run_id, worker_id, generation, execution_id, outcome, proof)
        except Exception:
            # The journal may be unreachable after a side effect. Attempt physical
            # cleanup but keep the durable lock for later reconciliation.
            try:
                adapters.cleanup()
            except Exception:
                pass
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
        manifest, repo = adapters.resolve(grant)
        oce_candidate._commit(repo, manifest['source_commit'])
        state = tx(journal.pin_manifest, run_id, worker_id, generation, manifest)
    except (ValueError, KeyError, TypeError, OSError):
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
            state = finish_or_cleanup(generation, execution_id, outcome)
        try:
            cleaned = adapters.cleanup() is True
        except Exception:
            cleaned = False
        if not cleaned:
            tx(journal.cleanup, run_id, worker_id, generation, False)
            return {'state': 'cleanup_blocked'}
        if observation != 'fail' or ordinal == journal.MAX_ATTEMPTS:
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
        except Exception:
            state = tx(journal.abort_preparation, run_id, worker_id, generation)
            state = tx(journal.cleanup, run_id, worker_id, generation, True)
            if adapters.authorized(grant) is not True:
                tx(journal.interrupt, run_id, 'revoked')
                return {'state': 'revoked'}
            adapters.publish(state, run_id)
            return {'state': 'publishing'}
        repo, candidate_sha = next_repo, next_sha
    raise WorkerError('attempt loop failed to terminate')
