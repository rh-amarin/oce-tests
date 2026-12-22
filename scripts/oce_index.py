#!/usr/bin/env python3
"""Deterministic, sanitized latest compatibility index updates.

The caller authenticates evidence and sequence before calling. This module
never contacts GitHub, signs evidence, writes a PR or makes a merge decision.
"""
import copy
import hashlib
import json
import re

import oce_manifest
import oce_agent_runtime

RUN = re.compile(r'^[A-Za-z0-9._-]{1,120}$')
REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')


class IndexError(ValueError):
    pass


def _validate_index(index):
    if (not isinstance(index, dict) or set(index) not in ({'version', 'pairs'}, {'version', 'pairs', 'unresolved'}) or
            type(index.get('version')) is not int or index['version'] != 1 or
            not isinstance(index.get('pairs'), dict) or
            ('unresolved' in index and not isinstance(index['unresolved'], dict))):
        raise IndexError('invalid index')


def update_unresolved(index, *, run_id, sequence, issue, action_run, repository):
    """Record an inconclusive request whose OCE/OpenShell pair is unknown."""
    _validate_index(index)
    if not isinstance(run_id, str) or not RUN.fullmatch(run_id) or not isinstance(repository, str) or not REPO.fullmatch(repository):
        raise IndexError('invalid run or repository identity')
    if any(type(x) is not int or x < 1 for x in (sequence, issue, action_run)):
        raise IndexError('invalid numeric result fields')
    record = {'run_id': run_id, 'sequence': sequence, 'issue': issue, 'outcome': 'inconclusive',
              'actions_url': f'https://github.com/{repository}/actions/runs/{action_run}'}
    value = copy.deepcopy(index)
    unresolved = value.setdefault('unresolved', {})
    previous = unresolved.get(str(issue))
    if previous is not None:
        if not isinstance(previous, dict) or type(previous.get('sequence')) is not int:
            raise IndexError('existing request result is invalid')
        if previous['sequence'] > sequence:
            return value
        if previous['sequence'] == sequence:
            if previous == record:
                return value
            raise IndexError('conflicting result for acceptance sequence')
    unresolved[str(issue)] = record
    return value


def update(index, manifest, *, run_id, sequence, issue, action_run, repository, outcome, attempts, tested_commit, authenticated):
    if authenticated is not True:
        raise IndexError('result evidence is not authenticated')
    _validate_index(index)
    if not isinstance(run_id, str) or not RUN.fullmatch(run_id) or not isinstance(repository, str) or not REPO.fullmatch(repository):
        raise IndexError('invalid run or repository identity')
    if any(type(x) is not int or x < 1 for x in (sequence, issue, action_run, attempts)) or attempts > 3:
        raise IndexError('invalid numeric result fields')
    if not isinstance(tested_commit, str) or not oce_manifest.SHA.fullmatch(tested_commit):
        raise IndexError('invalid tested commit')
    if outcome not in ('pass', 'fail', 'inconclusive'):
        raise IndexError('invalid result')
    try:
        inputs = oce_manifest.validate(manifest)
        manifest_digest = oce_manifest.identity(inputs)
    except oce_manifest.ManifestError as exc:
        raise IndexError('invalid input manifest') from exc
    pair = {'oce_revision': inputs['oce_revision'], 'controller_image': inputs['controller_image'],
            'runtime_image': inputs['runtime_image'], 'openshell_version': inputs['openshell_version'],
            'openshell_build': inputs['openshell_build']}
    key = hashlib.sha256(json.dumps(pair, sort_keys=True, separators=(',', ':')).encode('ascii')).hexdigest()
    record = {'run_id': run_id, 'sequence': sequence, 'issue': issue,
              'actions_url': f'https://github.com/{repository}/actions/runs/{action_run}',
              'outcome': outcome, 'attempts': attempts, 'source_commit': tested_commit,
              'base_commit': inputs['source_commit'],
              'manifest_sha256': manifest_digest, 'pair': pair}
    value = copy.deepcopy(index)
    previous = value['pairs'].get(key)
    if previous is not None:
        if not isinstance(previous, dict) or type(previous.get('sequence')) is not int:
            raise IndexError('existing result is invalid')
        if previous['sequence'] > sequence:
            return value
        if previous['sequence'] == sequence:
            if previous == record:
                return value
            raise IndexError('conflicting result for acceptance sequence')
    value['pairs'][key] = record
    return value


def update_from_journal(index, journal, run_id, *, repository, action_run):
    """Publish the baseline outcome or verified repair from a trusted journal.

    The caller must authenticate the journal ref and its writer. Raw agent or
    installer output is not accepted as a journal or publication authority.
    """
    if not isinstance(journal, dict) or journal.get('version') != 1:
        raise IndexError('invalid journal')
    run = (journal.get('runs') or {}).get(run_id)
    if not isinstance(run, dict) or run.get('state') not in ('publishing', 'awaiting_merge', 'finalizing', 'complete'):
        raise IndexError('run is not ready for publication')
    if (journal.get('owner') or {}).get('run_id') == run_id:
        raise IndexError('run still owns test resources')
    attempts = run.get('attempts')
    manifest_record = run.get('manifest')
    if not isinstance(attempts, list) or len(attempts) > 3:
        raise IndexError('run evidence is incomplete')
    if not attempts:
        try:
            return update_unresolved(index, run_id=run_id, sequence=run['sequence'],
                                     issue=run['grant']['issue_number'], action_run=action_run, repository=repository)
        except (KeyError, TypeError):
            raise IndexError('run evidence is incomplete') from None
    if not isinstance(manifest_record, dict):
        raise IndexError('run evidence is incomplete')
    try:
        manifest = oce_manifest.validate(manifest_record['inputs'])
        manifest_sha = oce_manifest.identity(manifest)
        if manifest_record['sha256'] != manifest_sha:
            raise IndexError('manifest identity mismatch')
        if not all(isinstance(item, dict) for item in attempts):
            raise IndexError('invalid attempt record')
        if [item.get('ordinal') for item in attempts] != list(range(1, len(attempts) + 1)):
            raise IndexError('attempt order is invalid')
        if any(item.get('status') not in ('pass', 'fail', 'inconclusive') for item in attempts):
            raise IndexError('attempt outcome is unresolved')
        passed = [item for item in attempts if item['status'] == 'pass']
        if passed:
            if len(passed) != 1 or passed[0] is not attempts[-1]:
                raise IndexError('passing attempt is not final')
            selected = passed[0]
            evidence = selected.get('evidence')
            if not isinstance(evidence, dict) or evidence.get('candidate_sha') != selected['candidate_sha'] or evidence.get('manifest_sha256') != manifest_sha:
                raise IndexError('passing evidence does not match the attempt')
            if (evidence.get('controller_image') != manifest['controller_image'] or
                    evidence.get('runtime_image') != manifest['runtime_image'] or
                    evidence.get('openshell_version') != manifest['openshell_version'] or
                    evidence.get('openshell_build') != manifest['openshell_build'] or
                    not oce_agent_runtime.valid_proof(evidence)):
                raise IndexError('passing evidence does not match the manifest')
            gateway = run.get('test_gateway')
            if gateway is not None and (not isinstance(gateway, dict) or
                    gateway.get('id') != manifest['openshell_gateway_id'] or
                    not isinstance(gateway.get('namespace'), str) or
                    not evidence['runtime_namespace'].startswith(gateway['namespace'] + '-')):
                raise IndexError('runtime evidence does not match the test gateway')
            outcome = 'pass'
        else:
            # Experimental candidate failures cannot replace the baseline result.
            selected = attempts[0]
            outcome = selected['status']
        issue = run['grant']['issue_number']
        return update(index, manifest, run_id=run_id, sequence=run['sequence'], issue=issue,
                      action_run=action_run, repository=repository, outcome=outcome,
                      attempts=len(attempts), tested_commit=selected['candidate_sha'], authenticated=True)
    except (KeyError, TypeError, oce_manifest.ManifestError):
        raise IndexError('run evidence is incomplete') from None
