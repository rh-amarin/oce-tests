#!/usr/bin/env python3
"""Select an unsuccessful installer proposal for an issue report.

The caller authenticates the journal and grant, protects candidate refs, and
reads the selected ref from GitHub. This module does not push, post or merge.
"""
import os
import re

import oce_candidate
import oce_manifest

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
        ordinal = len(attempts)
        branch = 'oce-candidate/issue-' + str(issue) + '-grant-' + match.group(2) + '-attempt-' + str(ordinal)
        recorded = (run.get('candidates') or {}).get(str(ordinal))
        if recorded != {'state': 'ready', 'ordinal': ordinal, 'branch': branch, 'candidate_sha': candidate}:
            raise ValueError
        return {'run_id': run_id, 'issue': issue, 'base_sha': base, 'candidate_sha': candidate,
                'status': attempts[-1]['status'], 'branch': branch}
    except (KeyError, TypeError, ValueError, oce_candidate.CandidateError, oce_manifest.ManifestError):
        raise ProposalError('proposal could not be authenticated') from None


def confirm(proposal, branch_head, *, journal):
    """Bind a validated proposal to the journal and a fresh GitHub ref read."""
    try:
        run = journal['runs'][proposal['run_id']]
        ordinal = len(run['attempts'])
        record = run['candidates'][str(ordinal)]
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
                record != {'state': 'ready', 'ordinal': ordinal, 'branch': proposal['branch'],
                           'candidate_sha': proposal['candidate_sha']}):
            raise ValueError
        return dict(proposal)
    except (KeyError, IndexError, AttributeError, TypeError, ValueError):
        raise ProposalError('proposal branch is not confirmed') from None
