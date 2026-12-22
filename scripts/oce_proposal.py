#!/usr/bin/env python3
"""Select an unsuccessful installer proposal for an issue report.

The caller authenticates the journal and grant, records publication intent,
and protects the proposal ref. This module never posts an issue or merges a PR.
"""
import os
import re
import subprocess

import oce_candidate
import oce_manifest
import redact

RUN = re.compile(r'^issue-([1-9][0-9]*)-grant-([1-9][0-9]*)$')


class ProposalError(ValueError):
    pass


def select(repo, journal, run_id):
    """Return a validated last candidate, or None when no fix was proposed."""
    match = RUN.fullmatch(run_id) if isinstance(run_id, str) else None
    if not isinstance(repo, str) or not os.path.isabs(repo) or not match or not isinstance(journal, dict) or journal.get('version') != 1:
        raise ProposalError('invalid proposal journal')
    try:
        run = journal['runs'][run_id]
        if (run['state'] not in ('publishing', 'awaiting_merge', 'finalizing', 'complete') or
                run.get('interrupt') is not None or (journal.get('owner') or {}).get('run_id') == run_id or
                run['grant']['issue_id'] != int(match.group(1)) or run['grant']['grant_id'] != int(match.group(2))):
            raise ValueError
        issue = run['grant']['issue_number']
        attempts = run['attempts']
        if type(issue) is not int or issue < 1 or not isinstance(attempts, list) or len(attempts) > 3:
            raise ValueError
        if not attempts:
            return None
        if any(not isinstance(item, dict) or item.get('status') not in ('pass', 'fail', 'inconclusive') for item in attempts):
            raise ValueError
        if [item.get('ordinal') for item in attempts] != list(range(1, len(attempts) + 1)):
            raise ValueError
        passed = [item for item in attempts if item['status'] == 'pass']
        if passed:
            if len(passed) != 1 or passed[0] is not attempts[-1]:
                raise ValueError
            return None
        manifest = oce_manifest.validate(run['manifest']['inputs'])
        if run['manifest']['sha256'] != oce_manifest.identity(manifest):
            raise ValueError
        base = manifest['source_commit']
        if attempts[0]['candidate_sha'] != base:
            raise ValueError
        candidate = attempts[-1]['candidate_sha']
        if candidate == base:
            return None
        oce_candidate.validate_candidate(repo, base, candidate)
        return {'run_id': run_id, 'issue': issue, 'base_sha': base, 'candidate_sha': candidate,
                'status': attempts[-1]['status'],
                'branch': 'oce-proposal/issue-' + str(issue) + '-grant-' + match.group(2)}
    except (KeyError, TypeError, ValueError, oce_candidate.CandidateError, oce_manifest.ManifestError):
        raise ProposalError('proposal could not be authenticated') from None


def confirm(proposal, branch_head, *, journal):
    """Bind a validated proposal to the journal and a fresh GitHub ref read."""
    try:
        run = journal['runs'][proposal['run_id']]
        record = run['proposal']
        match = RUN.fullmatch(proposal['run_id'])
        if (not match or journal.get('version') != 1 or
                run.get('state') not in ('publishing', 'awaiting_merge', 'finalizing', 'complete') or
                run.get('interrupt') is not None or (journal.get('owner') or {}).get('run_id') == proposal['run_id'] or
                run['grant']['issue_id'] != int(match.group(1)) or run['grant']['grant_id'] != int(match.group(2)) or
                run['grant']['issue_number'] != proposal['issue'] or
                run['manifest']['inputs']['source_commit'] != proposal['base_sha'] or
                run['attempts'][-1]['candidate_sha'] != proposal['candidate_sha'] or
                run['attempts'][-1]['status'] != proposal['status'] or
                set(proposal) != {'run_id', 'issue', 'base_sha', 'candidate_sha', 'status', 'branch'} or
                not isinstance(branch_head, str) or branch_head != proposal['candidate_sha'] or
                record != {'state': 'published', 'branch': proposal['branch'],
                           'candidate_sha': proposal['candidate_sha'], 'base_sha': proposal['base_sha'],
                           'status': proposal['status']}):
            raise ValueError
        return dict(proposal)
    except (KeyError, IndexError, AttributeError, TypeError, ValueError):
        raise ProposalError('proposal branch is not confirmed') from None


def _remote(repo, env, args, *, collect, timeout):
    return subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', repo, *args], env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if collect else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=timeout, check=False)


def push(repo, journal, run_id, *, askpass, authenticated, authorized):
    """Create the reserved same-repository ref and confirm its exact remote head.

    Push rejection or timeout is reconciled by reading the ref. A different or
    unreadable head is never overwritten and requires later reconciliation.
    """
    if authenticated is not True or authorized is not True or not isinstance(askpass, str) or not os.path.isabs(askpass):
        raise ProposalError('protected publication authority is required')
    proposal = select(repo, journal, run_id)
    try:
        record = journal['runs'][run_id]['proposal']
        if proposal is None or record != {'state': 'creating', 'branch': proposal['branch'],
                                          'candidate_sha': proposal['candidate_sha'], 'base_sha': proposal['base_sha'],
                                          'status': proposal['status']}:
            raise ValueError
        raw = oce_candidate._git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                                 '--unified=0', proposal['base_sha'], proposal['candidate_sha'], '--', 'install-oce.sh').stdout
        if len(raw) > 120_000:
            raise ValueError
        added = '\n'.join(line[1:] for line in raw.decode('utf-8').splitlines()
                          if line.startswith('+') and not line.startswith('+++'))
        if any(regex.sub(replacement, added) != added for regex, replacement in redact.PATTERNS + redact.WEAK):
            raise ValueError
    except (KeyError, TypeError, UnicodeError, ValueError, oce_candidate.CandidateError):
        raise ProposalError('proposal is not safe to publish') from None
    remote = 'https://github.com/rh-amarin/oce-tests.git'
    ref = 'refs/heads/' + proposal['branch']
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_NO_REPLACE_OBJECTS': '1',
                'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': askpass})
    try:
        try:
            _remote(repo, env, ['push', '--quiet', '--force-with-lease=' + ref + ':',
                                remote, proposal['candidate_sha'] + ':' + ref], collect=False, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            pass
        result = _remote(repo, env, ['ls-remote', '--refs', remote, ref], collect=True, timeout=60)
        if result.returncode or len(result.stdout) > 1000:
            raise ValueError
        rows = result.stdout.decode('ascii').splitlines()
        if rows != [proposal['candidate_sha'] + '\t' + ref]:
            raise ValueError
        return proposal
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        raise ProposalError('proposal push requires reconciliation') from None
