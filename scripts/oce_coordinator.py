#!/usr/bin/env python3
"""Pure state transitions for the protected OCE Git-ref journal.

Mutations are persisted with RefStore's compare-and-swap. This module does not
perform GitHub authorization, dispatch tests, provide a credential broker, or
fence an external worker; the caller must enforce those separately.
"""
import copy
import hashlib
import re

import oce_manifest
import oce_grpc_exec

MAX_ATTEMPTS = 3


class CoordinationError(ValueError):
    pass


def initial_state():
    return {'version': 1, 'next_sequence': 1, 'generation': 0, 'owner': None, 'gateway': None, 'runs': {}}


def _state(state):
    if not isinstance(state, dict) or state.get('version') != 1 or not isinstance(state.get('runs'), dict):
        raise CoordinationError('invalid journal state')
    return copy.deepcopy(state)


def accept(state, run_id, grant):
    """Record one validated human grant; retries for the identical run are idempotent."""
    value = _state(state)
    if not isinstance(run_id, str) or not run_id or not isinstance(grant, dict):
        raise CoordinationError('invalid run or grant')
    required = ('repository_id', 'issue_id', 'issue_number', 'grant_id', 'actor_id', 'request_sha256', 'request')
    if any(key not in grant for key in required):
        raise CoordinationError('incomplete grant')
    existing = value['runs'].get(run_id)
    if existing is not None:
        if existing.get('grant') == grant:
            return value
        raise CoordinationError('run identity already belongs to a different grant')
    for other in value['runs'].values():
        old = other['grant']
        if old['repository_id'] == grant['repository_id'] and (old['issue_id'] == grant['issue_id'] or old['grant_id'] == grant['grant_id']):
            raise CoordinationError('issue or grant already accepted')
    seq = value.get('next_sequence')
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise CoordinationError('invalid acceptance sequence')
    value['runs'][run_id] = {'grant': copy.deepcopy(grant), 'sequence': seq, 'state': 'queued', 'attempts': [], 'manifest': None, 'pr': None, 'interrupt': None}
    value['next_sequence'] = seq + 1
    return value


def interrupt(state, run_id, reason):
    """Record an authorized stop request; never release active resources here."""
    value = _state(state)
    if reason not in ('cancelled', 'revoked', 'superseded'):
        raise CoordinationError('invalid interrupt')
    run = value['runs'].get(run_id)
    if not isinstance(run, dict) or run['state'] in ('complete', 'cancelled', 'revoked', 'superseded'):
        raise CoordinationError('run cannot be interrupted')
    if run.get('interrupt') not in (None, reason):
        raise CoordinationError('run already has a different interrupt')
    run['interrupt'] = reason
    if run['state'] in ('queued', 'publishing', 'awaiting_merge'):
        run['state'] = reason
    return value


def claim(state, run_id, worker_id):
    """Claim the first queued run; ownership never expires or transfers silently."""
    value = _state(state)
    if not isinstance(worker_id, str) or not worker_id:
        raise CoordinationError('missing worker identity')
    if value.get('owner') is not None:
        raise CoordinationError('cluster is owned or awaiting reconciliation')
    run = value['runs'].get(run_id)
    queued = [r['sequence'] for r in value['runs'].values() if r['state'] == 'queued']
    if not run or run['state'] != 'queued' or not queued or run['sequence'] != min(queued):
        raise CoordinationError('run is not first in the queue')
    generation = value.get('generation')
    if not isinstance(generation, int) or isinstance(generation, bool) or generation < 0:
        raise CoordinationError('invalid generation')
    value['generation'] = generation + 1
    value['owner'] = {'run_id': run_id, 'worker_id': worker_id, 'generation': generation + 1}
    run['state'] = 'preparing'
    return value


def _owned(value, run_id, worker_id, generation):
    if value.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation}:
        raise CoordinationError('worker does not own the current generation')
    run = value['runs'].get(run_id)
    if not isinstance(run, dict):
        raise CoordinationError('run not found')
    return run


def record_pr(state, run_id, worker_id, generation, number, branch):
    """Record the one draft PR for this issue after trusted forge verification."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run.get('interrupt') is not None:
        raise CoordinationError('run was interrupted')
    if run['state'] != 'preparing' or type(number) is not int or number < 1:
        raise CoordinationError('invalid PR identity')
    expected = 'oce-agent/issue-' + str(run['grant']['issue_number'])
    if branch != expected:
        raise CoordinationError('unexpected PR branch')
    record = {'number': number, 'branch': branch}
    if run.get('pr') not in (None, record):
        raise CoordinationError('run already has a different PR')
    run['pr'] = record
    return value


def pin_manifest(state, run_id, worker_id, generation, manifest):
    """Freeze resolved external inputs once for all attempts in this run."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run.get('interrupt') is not None:
        raise CoordinationError('run was interrupted')
    if run['state'] != 'preparing':
        raise CoordinationError('run is not preparing')
    try:
        identity = oce_manifest.identity(manifest)
    except oce_manifest.ManifestError as exc:
        raise CoordinationError('invalid immutable input manifest') from exc
    gateway = run.get('test_gateway')
    if gateway is not None and (gateway.get('state') != 'ready' or
            gateway.get('id') != manifest['openshell_gateway_id'] or
            gateway.get('version') != manifest['openshell_version'] or
            gateway.get('build') != manifest['openshell_build']):
        raise CoordinationError('manifest does not match the recorded test gateway')
    record = {'sha256': identity, 'inputs': copy.deepcopy(manifest)}
    if run.get('manifest') not in (None, record):
        raise CoordinationError('run inputs are already pinned')
    run['manifest'] = record
    return value


def reserve_gateway_creation(state, run_id, worker_id, generation):
    """Record one creation intent before calling the non-idempotent API."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run.get('interrupt') is not None:
        raise CoordinationError('run was interrupted')
    if run['state'] != 'preparing' or value.get('gateway') is not None:
        raise CoordinationError('gateway is already recorded or needs reconciliation')
    value['gateway'] = {'state': 'creating', 'run_id': run_id, 'generation': generation}
    return value


def record_gateway(state, run_id, worker_id, generation, gateway_id):
    """Record a gateway after the trusted adapter has verified its identity."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run.get('interrupt') is not None:
        raise CoordinationError('run was interrupted')
    if run['state'] != 'preparing' or not isinstance(gateway_id, str) or not gateway_id:
        raise CoordinationError('invalid gateway identity')
    current = value.get('gateway')
    if current is not None and current not in (
        {'state': 'creating', 'run_id': run_id, 'generation': generation},
        {'state': 'ready', 'id': gateway_id},
    ):
        raise CoordinationError('gateway identity changed or needs reconciliation')
    value['gateway'] = {'state': 'ready', 'id': gateway_id}
    return value


def reserve_test_gateway(state, run_id, worker_id, generation, name):
    """Reserve one disposable OCE runtime gateway before its creation."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    expected = 'oce-runtime-' + hashlib.sha256(run_id.encode()).hexdigest()[:16]
    if (run['state'] != 'preparing' or run.get('interrupt') is not None or
            name != expected or run.get('test_gateway') is not None):
        raise CoordinationError('invalid test gateway reservation')
    run['test_gateway'] = {'state': 'creating', 'name': name}
    return value


def record_test_gateway(state, run_id, worker_id, generation, gateway_id):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    record = run.get('test_gateway') or {}
    if (run['state'] != 'preparing' or record.get('state') != 'creating' or
            not isinstance(gateway_id, str) or not re.fullmatch(r'[A-Za-z0-9]{10,64}', gateway_id) or
            (value.get('gateway') or {}).get('id') == gateway_id):
        raise CoordinationError('invalid test gateway identity')
    record['id'] = gateway_id
    record['state'] = 'provisioning'
    return value


def ready_test_gateway(state, run_id, worker_id, generation, gateway_id, version, build, namespace, cluster_id):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    record = run.get('test_gateway') or {}
    if (run['state'] != 'preparing' or record.get('state') != 'provisioning' or
            record.get('id') != gateway_id or not isinstance(version, str) or not oce_manifest.SAFE_ID.fullmatch(version) or
            not isinstance(build, str) or not oce_manifest.SAFE_ID.fullmatch(build) or
            not isinstance(namespace, str) or not re.fullmatch(r'openshell-[0-9a-f]{16}', namespace) or
            not isinstance(cluster_id, str) or not re.fullmatch(r'[A-Za-z0-9]{10,64}', cluster_id)):
        raise CoordinationError('test gateway readiness is invalid')
    record.update({'state': 'ready', 'version': version, 'build': build,
                   'namespace': namespace, 'cluster_id': cluster_id})
    return value


def mark_test_gateway_deleting(state, run_id, worker_id, generation, gateway_id, namespace, cluster_id):
    """Record deletion intent and immutable infrastructure identity first."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    record = run.get('test_gateway') or {}
    if (run['state'] not in ('preparing', 'cleaning', 'cleanup_blocked') or
            record.get('state') not in ('provisioning', 'ready') or record.get('id') != gateway_id or
            not isinstance(namespace, str) or not re.fullmatch(r'openshell-[0-9a-f]{16}', namespace) or
            not isinstance(cluster_id, str) or not re.fullmatch(r'[A-Za-z0-9]{10,64}', cluster_id) or
            record.get('namespace', namespace) != namespace or record.get('cluster_id', cluster_id) != cluster_id):
        raise CoordinationError('invalid test gateway deletion intent')
    record.update({'state': 'deleting', 'namespace': namespace, 'cluster_id': cluster_id})
    return value


def record_test_gateway_delete_accepted(state, run_id, worker_id, generation, gateway_id):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    record = run.get('test_gateway') or {}
    if (run['state'] not in ('preparing', 'cleaning', 'cleanup_blocked') or
            record.get('state') != 'deleting' or record.get('id') != gateway_id):
        raise CoordinationError('gateway deletion was not reserved')
    record['delete_accepted'] = True
    return value


def clear_test_gateway(state, run_id, worker_id, generation, gateway_id, confirmed_absent):
    """Record independently verified gateway cleanup, never a delete request."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    record = run.get('test_gateway') or {}
    if (confirmed_absent is not True or run['state'] not in ('preparing', 'cleaning', 'cleanup_blocked') or
            record.get('state') not in ('provisioning', 'ready', 'deleting', 'removed') or record.get('id') != gateway_id):
        raise CoordinationError('test gateway absence is not confirmed')
    record['state'] = 'removed'
    return value


def reserve_candidate(state, run_id, worker_id, generation, candidate_sha):
    """Record intent to publish a repair commit before its test attempt."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    attempts = run.get('attempts')
    grant = run.get('grant') or {}
    if (run.get('state') != 'preparing' or run.get('interrupt') is not None or
            not isinstance(attempts, list) or not attempts or len(attempts) >= MAX_ATTEMPTS or
            attempts[-1].get('status') != 'fail' or
            not isinstance(candidate_sha, str) or not oce_manifest.SHA.fullmatch(candidate_sha) or
            candidate_sha == attempts[-1].get('candidate_sha') or
            type(grant.get('issue_number')) is not int or grant['issue_number'] < 1 or
            type(grant.get('grant_id')) is not int or grant['grant_id'] < 1):
        raise CoordinationError('candidate cannot be reserved')
    ordinal = len(attempts) + 1
    branch = 'oce-candidate/issue-' + str(grant['issue_number']) + '-grant-' + str(grant['grant_id']) + '-attempt-' + str(ordinal)
    candidates = run.setdefault('candidates', {})
    if not isinstance(candidates, dict):
        raise CoordinationError('candidate journal is invalid')
    record = {'state': 'creating', 'ordinal': ordinal, 'branch': branch, 'candidate_sha': candidate_sha}
    if str(ordinal) in candidates:
        raise CoordinationError('candidate reservation already exists; reconcile it')
    candidates[str(ordinal)] = record
    return value


def record_candidate(state, run_id, worker_id, generation, ordinal, branch, candidate_sha):
    """Record an authenticated remote-ref observation for a repair candidate."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    candidates = run.get('candidates') or {}
    record = candidates.get(str(ordinal)) if isinstance(candidates, dict) else None
    if (run.get('state') != 'preparing' or run.get('interrupt') is not None or type(ordinal) is not int or
            ordinal != len(run.get('attempts', [])) + 1 or not isinstance(record, dict) or
            record.get('state') not in ('creating', 'ready') or record.get('branch') != branch or
            record.get('candidate_sha') != candidate_sha or record.get('ordinal') != ordinal):
        raise CoordinationError('candidate ref is not confirmed')
    record['state'] = 'ready'
    return value


def abandon_candidate(state, run_id, worker_id, generation, ordinal, observed_head):
    """Resolve an unused candidate intent after a complete remote-ref read."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    candidates = run.get('candidates') or {}
    record = candidates.get(str(ordinal)) if isinstance(candidates, dict) else None
    if (run.get('state') not in ('preparing', 'cleaning', 'cleanup_blocked') or type(ordinal) is not int or
            not isinstance(record, dict) or record.get('state') != 'creating' or
            observed_head != record.get('candidate_sha')):
        raise CoordinationError('candidate intent cannot be abandoned')
    record['state'] = 'abandoned'
    return value


def reserve_attempt(state, run_id, worker_id, generation, execution_id, candidate_sha):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run['state'] != 'preparing':
        raise CoordinationError('run is not preparing')
    if run.get('interrupt') is not None:
        raise CoordinationError('run was interrupted')
    if run.get('manifest') is None:
        raise CoordinationError('run inputs have not been pinned')
    if isinstance(value.get('gateway'), dict) and value['gateway'].get('state') == 'creating':
        raise CoordinationError('gateway creation needs reconciliation')
    if not isinstance(execution_id, str) or not execution_id or not isinstance(candidate_sha, str) or not candidate_sha:
        raise CoordinationError('missing execution or candidate identity')
    attempts = run['attempts']
    if attempts:
        candidate = (run.get('candidates') or {}).get(str(len(attempts) + 1))
        if (not isinstance(candidate, dict) or candidate.get('state') != 'ready' or
                candidate.get('ordinal') != len(attempts) + 1 or candidate.get('candidate_sha') != candidate_sha):
            raise CoordinationError('repair candidate is not durably recorded')
    if len(attempts) >= MAX_ATTEMPTS:
        raise CoordinationError('attempt budget exhausted')
    if any(execution_id == attempt['execution_id'] for r in value['runs'].values() for attempt in r['attempts']):
        raise CoordinationError('execution identity already reserved')
    attempts.append({'ordinal': len(attempts) + 1, 'execution_id': execution_id, 'candidate_sha': candidate_sha, 'status': 'reserved'})
    run['state'] = 'testing'
    return value


def reserve_credential(state, run_id, worker_id, generation, execution_id, gateway_id, name):
    """Record one ephemeral gateway credential intent before creation."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (run['state'] != 'testing' or run.get('interrupt') is not None or not run['attempts'] or
            run['attempts'][-1]['execution_id'] != execution_id or
            not isinstance(gateway_id, str) or not re.fullmatch(r'[A-Za-z0-9]{10,64}', gateway_id) or
            not isinstance(name, str) or not re.fullmatch(r'oce-attempt-[a-z0-9-]{1,60}', name)):
        raise CoordinationError('invalid credential reservation')
    if (run['manifest']['inputs']['openshell_gateway_id'] != gateway_id or
            (value.get('gateway') or {}).get('id') == gateway_id):
        raise CoordinationError('credential is not scoped to the test gateway')
    attempt = run['attempts'][-1]
    if attempt.get('credential') is not None:
        raise CoordinationError('credential intent already exists')
    attempt['credential'] = {'state': 'creating', 'gateway_id': gateway_id, 'name': name}
    return value


def record_credential(state, run_id, worker_id, generation, execution_id, account_id, subject):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (run['state'] != 'testing' or not run['attempts'] or
            run['attempts'][-1]['execution_id'] != execution_id or
            not isinstance(account_id, str) or not re.fullmatch(r'[A-Za-z0-9]{10,64}', account_id)):
        raise CoordinationError('invalid credential identity')
    credential = run['attempts'][-1].get('credential') or {}
    if credential.get('state') != 'creating':
        raise CoordinationError('credential creation was not reserved')
    if (not isinstance(subject, str) or
            not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', subject)):
        raise CoordinationError('invalid credential subject')
    credential['state'] = 'active'
    credential['account_id'] = account_id
    credential['subject'] = subject
    return value


def clear_credential(state, run_id, worker_id, generation, execution_id, confirmed_absent):
    """Record trusted confirmation that a revoked/uncertain credential is absent."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (confirmed_absent is not True or run['state'] not in ('testing', 'cleaning', 'cleanup_blocked') or
            not run['attempts'] or run['attempts'][-1]['execution_id'] != execution_id):
        raise CoordinationError('credential absence is not confirmed')
    credential = run['attempts'][-1].get('credential') or {}
    if credential.get('state') not in ('creating', 'active', 'revoked'):
        raise CoordinationError('credential was not reserved')
    credential['state'] = 'revoked'
    return value


def reserve_relay(state, run_id, worker_id, generation, execution_id, namespace, host):
    """Record an isolated relay namespace before creating its secret."""
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (run['state'] != 'testing' or run.get('interrupt') is not None or not run['attempts'] or
            run['attempts'][-1]['execution_id'] != execution_id or
            not isinstance(execution_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,120}', execution_id)):
        raise CoordinationError('invalid relay reservation')
    expected = 'oce-relay-' + hashlib.sha256(execution_id.encode()).hexdigest()[:16]
    if (namespace != expected or not isinstance(host, str) or len(host) > 253 or
            not host.startswith(namespace + '.') or not re.fullmatch(r'[a-z0-9][a-z0-9.-]*[a-z0-9]', host)):
        raise CoordinationError('invalid relay identity')
    attempt = run['attempts'][-1]
    if (attempt.get('credential') or {}).get('state') != 'active' or attempt.get('relay') is not None:
        raise CoordinationError('credential is not active or relay intent exists')
    attempt['relay'] = {'state': 'creating', 'namespace': namespace, 'host': host}
    return value


def record_relay_namespace(state, run_id, worker_id, generation, execution_id, namespace_uid):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (run['state'] != 'testing' or not run['attempts'] or
            run['attempts'][-1]['execution_id'] != execution_id or
            not isinstance(namespace_uid, str) or not re.fullmatch(r'[A-Za-z0-9-]{10,64}', namespace_uid)):
        raise CoordinationError('invalid relay namespace identity')
    relay = run['attempts'][-1].get('relay') or {}
    if relay.get('state') != 'creating' or relay.get('namespace_uid') is not None:
        raise CoordinationError('relay namespace was not reserved')
    relay['namespace_uid'] = namespace_uid
    return value


def record_relay(state, run_id, worker_id, generation, execution_id):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (run['state'] != 'testing' or not run['attempts'] or
            run['attempts'][-1]['execution_id'] != execution_id):
        raise CoordinationError('invalid relay identity')
    relay = run['attempts'][-1].get('relay') or {}
    if relay.get('state') != 'creating' or not relay.get('namespace_uid'):
        raise CoordinationError('relay namespace is not durably recorded')
    relay['state'] = 'active'
    return value


def clear_relay(state, run_id, worker_id, generation, execution_id, confirmed_absent):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if (confirmed_absent is not True or run['state'] not in ('testing', 'cleaning', 'cleanup_blocked') or
            not run['attempts'] or run['attempts'][-1]['execution_id'] != execution_id):
        raise CoordinationError('relay absence is not confirmed')
    relay = run['attempts'][-1].get('relay') or {}
    if relay.get('state') not in ('creating', 'active', 'removed'):
        raise CoordinationError('relay was not reserved')
    relay['state'] = 'removed'
    return value


def abort_preparation(state, run_id, worker_id, generation):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run['state'] != 'preparing':
        raise CoordinationError('run is not preparing')
    run['state'] = 'cleaning'
    return value


def finish_attempt(state, run_id, worker_id, generation, execution_id, outcome, evidence=None):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run['state'] != 'testing' or not run['attempts'] or run['attempts'][-1]['execution_id'] != execution_id:
        raise CoordinationError('attempt is not the active execution')
    if outcome not in ('pass', 'fail', 'inconclusive'):
        raise CoordinationError('invalid outcome')
    if run.get('interrupt') is not None and outcome != 'inconclusive':
        raise CoordinationError('interrupted attempts must be inconclusive')
    if outcome == 'pass':
        # These fields must be assembled by a protected verifier, not by the
        # installer. Recording them does not itself authenticate that verifier.
        expected = run['manifest']
        inputs = expected['inputs']
        keys = {'candidate_sha', 'manifest_sha256', 'agent_run_id', 'challenge_sha256',
                'controller_image', 'runtime_image', 'openshell_version', 'openshell_build'}
        if not isinstance(evidence, dict) or set(evidence) != keys:
            raise CoordinationError('pass requires complete protected evidence')
        if (evidence['candidate_sha'] != run['attempts'][-1]['candidate_sha'] or
                evidence['manifest_sha256'] != expected['sha256'] or
                evidence['controller_image'] != inputs['controller_image'] or
                evidence['runtime_image'] != inputs['runtime_image'] or
                evidence['openshell_version'] != inputs['openshell_version'] or
                evidence['openshell_build'] != inputs['openshell_build'] or
                not isinstance(evidence['agent_run_id'], str) or not evidence['agent_run_id'] or
                not isinstance(evidence['challenge_sha256'], str) or
                not oce_manifest.HEX256.fullmatch(evidence['challenge_sha256'])):
            raise CoordinationError('pass evidence does not match the reserved attempt')
        run['attempts'][-1]['evidence'] = copy.deepcopy(evidence)
    elif outcome == 'fail' and evidence is not None:
        if (not isinstance(evidence, dict) or set(evidence) != {'failed_step'} or
                not isinstance(evidence['failed_step'], str) or not oce_grpc_exec.STAGE.fullmatch(
                    ('OCE installation: FAIL (failed step: ' + evidence['failed_step'] + ')').encode('utf-8'))):
            raise CoordinationError('failure stage is invalid')
        run['attempts'][-1]['failure'] = {'failed_step': evidence['failed_step']}
    elif evidence is not None:
        raise CoordinationError('inconclusive attempts cannot carry failure evidence')
    run['attempts'][-1]['status'] = outcome
    run['state'] = 'cleaning'
    return value


def cleanup(state, run_id, worker_id, generation, cleaned, retry=False):
    value = _state(state)
    run = _owned(value, run_id, worker_id, generation)
    if run['state'] not in ('cleaning', 'cleanup_blocked') or not isinstance(cleaned, bool):
        raise CoordinationError('cleanup cannot be recorded')
    candidates = run.get('candidates') or {}
    if cleaned and (not isinstance(candidates, dict) or any(
            not isinstance(item, dict) or item.get('state') not in ('ready', 'abandoned') for item in candidates.values())):
        raise CoordinationError('candidate publication needs reconciliation')
    if cleaned and run['attempts']:
        credential = run['attempts'][-1].get('credential')
        if credential is not None and credential.get('state') != 'revoked':
            raise CoordinationError('ephemeral credential needs reconciliation')
        relay = run['attempts'][-1].get('relay')
        if relay is not None and relay.get('state') != 'removed':
            raise CoordinationError('inference relay needs reconciliation')
    if cleaned and run.get('test_gateway') is not None:
        expected = 'ready' if retry else 'removed'
        if run['test_gateway'].get('state') != expected:
            raise CoordinationError('test gateway needs reconciliation')
    if cleaned and isinstance(value.get('gateway'), dict) and value['gateway'].get('state') == 'creating':
        raise CoordinationError('uncertain gateway creation requires reconciliation')
    if not cleaned:
        run['state'] = 'cleanup_blocked'
    elif run.get('interrupt') is not None:
        run['state'] = run['interrupt']
        value['owner'] = None
    elif retry:
        if not run['attempts'] or len(run['attempts']) >= MAX_ATTEMPTS or run['attempts'][-1]['status'] != 'fail':
            raise CoordinationError('run cannot retry')
        run['state'] = 'preparing'
    else:
        run['state'] = 'publishing'
        value['owner'] = None
    return value


def reserve_proposal(state, run_id):
    """Record intent before publishing an unsuccessful installer proposal."""
    value = _state(state)
    run = value['runs'].get(run_id)
    try:
        match = re.fullmatch(r'issue-([1-9][0-9]*)-grant-([1-9][0-9]*)', run_id)
        if (not match or not isinstance(run, dict) or run['state'] != 'publishing' or
                run.get('interrupt') is not None or (value.get('owner') or {}).get('run_id') == run_id or
                run['grant']['issue_id'] != int(match.group(1)) or run['grant']['grant_id'] != int(match.group(2))):
            raise ValueError
        issue = run['grant']['issue_number']
        attempts = run['attempts']
        if (type(issue) is not int or issue < 1 or not isinstance(attempts, list) or not attempts or
                any(item['status'] == 'pass' for item in attempts) or
                attempts[-1]['status'] not in ('fail', 'inconclusive')):
            raise ValueError
        base = run['manifest']['inputs']['source_commit']
        candidate = attempts[-1]['candidate_sha']
        if (not isinstance(base, str) or not oce_manifest.SHA.fullmatch(base) or
                not isinstance(candidate, str) or not oce_manifest.SHA.fullmatch(candidate) or candidate == base):
            raise ValueError
        record = {'state': 'creating', 'branch': 'oce-proposal/issue-' + str(issue) + '-grant-' + match.group(2),
                  'candidate_sha': candidate, 'base_sha': base, 'status': attempts[-1]['status']}
        existing = run.get('proposal')
        if existing is None:
            run['proposal'] = record
        elif existing != record:
            raise ValueError
        return value
    except (KeyError, TypeError, ValueError):
        raise CoordinationError('proposal cannot be reserved') from None


def record_proposal(state, run_id, branch, candidate_sha):
    """Record a fresh authenticated observation of the proposed-fix ref."""
    value = _state(state)
    run = value['runs'].get(run_id)
    record = run.get('proposal') if isinstance(run, dict) else None
    if (not isinstance(run, dict) or run.get('state') not in ('publishing', 'awaiting_merge', 'finalizing') or
            run.get('interrupt') is not None or not isinstance(record, dict) or record.get('state') not in ('creating', 'published') or
            record.get('branch') != branch or record.get('candidate_sha') != candidate_sha):
        raise CoordinationError('proposal ref is not confirmed')
    record['state'] = 'published'
    return value


def record_publication(state, run_id, pr_number, result_sha, action_run):
    """Record an authenticated PR head after its conditional branch update.

    Callers must reconcile an uncertain push before this transition. The
    journal alone does not authenticate the branch or grant merge authority.
    """
    value = _state(state)
    run = value['runs'].get(run_id)
    if (not isinstance(run, dict) or type(pr_number) is not int or pr_number < 1 or
            type(action_run) is not int or action_run < 1):
        raise CoordinationError('invalid publication identity')
    if not isinstance(result_sha, str) or not oce_manifest.SHA.fullmatch(result_sha):
        raise CoordinationError('invalid publication commit')
    record = {'pr_number': pr_number, 'result_sha': result_sha, 'action_run': action_run}
    if run.get('state') == 'awaiting_merge' and run.get('publication') == record and run.get('interrupt') is None:
        return value
    if (run.get('state') != 'publishing' or run.get('interrupt') is not None or
        (run.get('pr') or {}).get('number') != pr_number or
        (value.get('owner') or {}).get('run_id') == run_id):
        raise CoordinationError('run is not ready for publication')
    run['publication'] = record
    run['state'] = 'awaiting_merge'
    return value


def record_merge(state, run_id, pr_number, result_sha, merge_sha):
    """Record a merge observed from the trusted GitHub API, not an intent."""
    value = _state(state)
    run = value['runs'].get(run_id)
    if not isinstance(run, dict) or not isinstance(merge_sha, str) or not oce_manifest.SHA.fullmatch(merge_sha):
        raise CoordinationError('invalid merge observation')
    record = run.get('publication')
    matches = isinstance(record, dict) and record.get('pr_number') == pr_number and record.get('result_sha') == result_sha
    if run.get('state') == 'finalizing' and matches and run.get('merge_sha') == merge_sha:
        return value
    if run.get('state') != 'awaiting_merge' or run.get('interrupt') is not None or not matches:
        raise CoordinationError('merge observation does not match the publication')
    run['merge_sha'] = merge_sha
    run['state'] = 'finalizing'
    return value


def complete(state, run_id, report_id):
    """Record a reconciled issue report created by the trusted reporter."""
    value = _state(state)
    run = value['runs'].get(run_id)
    if not isinstance(run, dict) or type(report_id) is not int or report_id < 1:
        raise CoordinationError('invalid report identity')
    if run.get('state') == 'complete' and run.get('report_id') == report_id:
        return value
    if run.get('state') != 'finalizing':
        raise CoordinationError('run is not finalizing')
    proposal = run.get('proposal')
    if proposal is not None and (not isinstance(proposal, dict) or proposal.get('state') != 'published'):
        raise CoordinationError('proposal publication needs reconciliation')
    run['report_id'] = report_id
    run['state'] = 'complete'
    return value


def transact(store, operation, *args, **kwargs):
    """Apply one pure transition using the store's compare-and-swap.

    A failed or uncertain publish is never retried here. Re-read and reconcile
    the operation identity before initiating external work.
    """
    base, previous = store.read()
    current = operation(previous, *args, **kwargs)
    if current == previous:
        return base, current
    commit = store.publish(base, current)
    return commit, current
