#!/usr/bin/env python3
"""Combine authenticated journal, live GitHub checks and proposed merge tree.

This is a pre-merge decision, not a GitHub App or a race-free merge operation.
The caller must authenticate and protect the journal writer, fetch current
GitHub data, and enforce branch protection against status spoofing and races.
"""
import json
import os
import re

import oce_github_gate
import oce_index
import oce_intake
import oce_merge_gate

REPOSITORY = 'rh-amarin/oce-tests'
RUN = re.compile(r'^issue-[1-9][0-9]*-grant-[1-9][0-9]*$')


class ControllerError(ValueError):
    pass


def assess(repo, journal, run_id, pr, checks, *, app_author_id, required_checks,
           journal_authenticated, authorize=oce_intake.revalidate):
    if journal_authenticated is not True or not os.path.isabs(repo):
        raise ControllerError('protected journal and repository are required')
    if not isinstance(run_id, str) or not RUN.fullmatch(run_id) or not isinstance(journal, dict):
        raise ControllerError('invalid journal identity')
    try:
        run = journal['runs'][run_id]
        grant = run['grant']
        publication = run['publication']
        issue = grant['issue_number']
        pr_number = run['pr']['number']
        head = publication['result_sha']
        action_run = publication['action_run']
        if (run['state'] != 'awaiting_merge' or run.get('interrupt') is not None or
                (journal.get('owner') or {}).get('run_id') == run_id or
                publication['pr_number'] != pr_number or pr.get('number') != pr_number or
                run['pr']['branch'] != 'oce-agent/issue-' + str(issue) or
                not isinstance(pr.get('body'), str) or '<!-- oce-run:' + run_id + ' -->' not in pr['body']):
            raise ControllerError('journal and PR identities do not match')
        attempts = run['attempts']
        if not isinstance(attempts, list) or not attempts or attempts[-1].get('status') != 'pass':
            raise ControllerError('automatic merge requires a passing attempt')
        tested = attempts[-1]['candidate_sha']
        base = pr['base']['sha']
        merge = pr['merge_commit_sha']
        if authorize(grant, REPOSITORY) is not True:
            raise ControllerError('issue authorization is no longer active')
        oce_github_gate.preflight(pr, issue=issue, expected_head=head, expected_base=base,
                                  app_author_id=app_author_id, required_checks=required_checks,
                                  check_runs=checks, authorized=True)
        for sha in (base, head, merge, tested):
            oce_merge_gate._commit(repo, sha)
        parents = oce_merge_gate._git(repo, 'rev-list', '--parents', '-n', '1', merge).stdout.decode('ascii').split()
        if parents != [merge, base, head]:
            raise ControllerError('merge commit does not combine the current base and head')
        entry = oce_merge_gate._git(repo, 'ls-tree', '-z', base, '--', oce_merge_gate.INDEX_PATH).stdout
        if not entry:
            previous = {'version': 1, 'pairs': {}}
        else:
            path = oce_merge_gate.INDEX_PATH.encode('ascii')
            if not entry.startswith(b'100644 blob ') or not entry.endswith(b'\t' + path + b'\0'):
                raise ControllerError('base index is invalid')
            size = int(oce_merge_gate._git(repo, 'cat-file', '-s', base + ':' + oce_merge_gate.INDEX_PATH).stdout.strip())
            if size > 2_000_000:
                raise ControllerError('base index exceeds limit')
            previous = json.loads(oce_merge_gate._git(repo, 'show', base + ':' + oce_merge_gate.INDEX_PATH).stdout)
        expected = oce_index.update_from_journal(previous, journal, run_id,
                                                 repository=REPOSITORY, action_run=action_run)
        result = oce_merge_gate.validate_merge_tree(repo, base, merge, tested, 'pass', True, expected)
        if result != 'verified-pass':
            raise ControllerError('merge tree is not a verified pass')
        return {'result': 'pass', 'pr': pr_number, 'head': head, 'base': base, 'merge': merge}
    except (KeyError, TypeError, AttributeError, ValueError, OSError):
        raise ControllerError('protected merge assessment failed') from None
