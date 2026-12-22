#!/usr/bin/env python3
"""Publish one reconciled issue report from a protected journal and merge.

The caller authenticates the journal, Git objects, GitHub App identity and
live grant. Unknown comment creation is reconciled by reading; it is not retried.
"""
import hashlib
import json
import os
import re
import subprocess

import oce_coordinator as journal
import oce_index
import oce_merge_gate as gate
import oce_proposal
import oce_report

REPOSITORY = 'rh-amarin/oce-tests'
RUN = re.compile(r'^issue-[1-9][0-9]*-grant-[1-9][0-9]*$')


class ReporterError(ValueError):
    pass


def verify_merge(repo, state, run_id, pr, app_author_id):
    """Verify the merged tree contains exactly the journal-derived result."""
    if not isinstance(repo, str) or not os.path.isabs(repo) or not isinstance(state, dict) or not RUN.fullmatch(run_id):
        raise ReporterError('invalid report inputs')
    try:
        run = state['runs'][run_id]
        grant, publication = run['grant'], run['publication']
        issue, number = grant['issue_number'], run['pr']['number']
        match = re.fullmatch(r'issue-([1-9][0-9]*)-grant-([1-9][0-9]*)', run_id)
        merge, head = run['merge_sha'], publication['result_sha']
        marker = '<!-- oce-run:' + run_id + ' -->'
        if (run['state'] != 'finalizing' or run.get('interrupt') is not None or
                (state.get('owner') or {}).get('run_id') == run_id or type(issue) is not int or issue < 1 or
                not match or grant.get('issue_id') != int(match.group(1)) or grant.get('grant_id') != int(match.group(2)) or
                type(app_author_id) is not int or app_author_id < 1 or not isinstance(pr, dict) or
                pr.get('number') != number or publication['pr_number'] != number or pr.get('state') != 'closed' or
                pr.get('merged') is not True or pr.get('merge_commit_sha') != merge or
                (pr.get('user') or {}).get('id') != app_author_id or
                run['pr']['branch'] != 'oce-agent/issue-' + str(issue) or
                (pr.get('head') or {}).get('ref') != run['pr']['branch'] or
                (pr.get('head') or {}).get('sha') != head or
                ((pr.get('head') or {}).get('repo') or {}).get('full_name', '').lower() != REPOSITORY or
                (pr.get('base') or {}).get('ref') != 'main' or
                ((pr.get('base') or {}).get('repo') or {}).get('full_name', '').lower() != REPOSITORY or
                not isinstance(pr.get('body'), str) or marker not in pr['body']):
            raise ValueError
        gate._commit(repo, merge)
        gate._commit(repo, head)
        parents = gate._git(repo, 'rev-list', '--parents', '-n', '1', merge).stdout.decode('ascii').split()
        if len(parents) != 3 or parents[0] != merge or parents[2] != head:
            raise ValueError
        base = parents[1]
        gate._commit(repo, base)
        entry = gate._git(repo, 'ls-tree', '-z', base, '--', gate.INDEX_PATH).stdout
        if not entry:
            previous = {'version': 1, 'pairs': {}}
        else:
            path = gate.INDEX_PATH.encode('ascii')
            if not entry.startswith(b'100644 blob ') or not entry.endswith(b'\t' + path + b'\0'):
                raise ValueError
            size = int(gate._git(repo, 'cat-file', '-s', base + ':' + gate.INDEX_PATH).stdout.strip())
            if size > 2_000_000:
                raise ValueError
            previous = json.loads(gate._git(repo, 'show', base + ':' + gate.INDEX_PATH).stdout)
        expected = oce_index.update_from_journal(previous, state, run_id,
                                                 repository=REPOSITORY, action_run=publication['action_run'])
        attempts = run['attempts']
        outcome = ('pass' if attempts and attempts[-1]['status'] == 'pass' else
                   attempts[0]['status'] if attempts else 'inconclusive')
        tested = attempts[-1]['candidate_sha'] if outcome == 'pass' else base
        expected_class = 'verified-pass' if outcome == 'pass' else 'index-only'
        if gate.validate_merge_tree(repo, base, merge, tested, outcome, True, expected) != expected_class:
            raise ValueError
        records = list(expected['pairs'].values()) + list(expected.get('unresolved', {}).values())
        matching = [item for item in records if isinstance(item, dict) and item.get('run_id') == run_id]
        if len(matching) != 1:
            raise ValueError
        return matching[0]
    except (KeyError, AttributeError, TypeError, UnicodeError, ValueError, OSError):
        raise ReporterError('merged result could not be authenticated') from None


def _find(comments, marker, body, author_id):
    if not isinstance(comments, list):
        raise ReporterError('issue comments could not be read')
    matches = []
    ids = set()
    for comment in comments:
        if not isinstance(comment, dict) or type(comment.get('id')) is not int or comment['id'] < 1 or comment['id'] in ids:
            raise ReporterError('issue comment listing is invalid')
        ids.add(comment['id'])
        text = comment.get('body')
        if not isinstance(text, str):
            raise ReporterError('issue comment listing is incomplete')
        if marker in text:
            if text != body or (comment.get('user') or {}).get('id') != author_id or (comment.get('user') or {}).get('type') != 'Bot':
                raise ReporterError('issue report marker is ambiguous')
            matches.append(comment['id'])
    if len(matches) > 1:
        raise ReporterError('issue report marker is ambiguous')
    return matches[0] if matches else None


def publish(repo, store, run_id, api, *, app_author_id, authenticated, authorize):
    if authenticated is not True or not callable(authorize):
        raise ReporterError('protected report authority is required')
    try:
        _, state = store.read()
        run = state['runs'][run_id]
        if run.get('state') == 'complete':
            return run['report_id']
        grant = run['grant']
        if authorize(grant) is not True:
            raise ValueError
        issue, number = grant['issue_number'], run['pr']['number']
        pr = api.pull(number)
        record = verify_merge(repo, state, run_id, pr, app_author_id)
        proposal = oce_proposal.select(repo, state, run_id)
        if proposal is not None:
            proposal = oce_proposal.confirm(proposal, api.ref_head(proposal['branch']), journal=state)
        body = oce_report.render(record, issue=issue, authenticated=True, proposal=proposal,
                                 proposal_authenticated=proposal is not None)
        digest = hashlib.sha256(body.encode('utf-8')).hexdigest()
        marker = '<!-- oce-run:' + run_id + ' -->'
        existing = run.get('report')
        if existing is not None and existing != {'state': 'creating', 'body_sha256': digest}:
            raise ValueError
        comment_id = _find(api.comments(issue), marker, body, app_author_id)
        if existing is None:
            journal.transact(store, journal.reserve_report, run_id, digest)
            if comment_id is None:
                if authorize(grant) is not True:
                    raise ValueError
                try:
                    api.create_comment(issue, body)
                except Exception:
                    pass
                # Always read back; even a successful response is not authority.
                comment_id = _find(api.comments(issue), marker, body, app_author_id)
        if comment_id is None:
            raise ValueError
        journal.transact(store, journal.complete, run_id, comment_id)
        return comment_id
    except (KeyError, AttributeError, TypeError, ValueError, OSError, journal.CoordinationError,
            oce_index.IndexError, oce_proposal.ProposalError, oce_report.ReportError):
        raise ReporterError('issue report requires reconciliation') from None


class GhClient:
    """Read and write only the fixed repository using the caller's App token."""
    @staticmethod
    def _call(args, data=None):
        try:
            proc = subprocess.run(['gh', 'api', *args], input=data, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=60, check=False)
            if proc.returncode or len(proc.stdout) > 10_000_000:
                raise ValueError
            return json.loads(proc.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise ReporterError('GitHub API request failed') from None

    def pull(self, number):
        if type(number) is not int or number < 1:
            raise ReporterError('invalid pull request')
        result = self._call([f'repos/{REPOSITORY}/pulls/{number}'])
        if not isinstance(result, dict) or result.get('number') != number:
            raise ReporterError('invalid pull request response')
        return result

    def comments(self, issue):
        if type(issue) is not int or issue < 1:
            raise ReporterError('invalid issue')
        pages = self._call(['--paginate', '--slurp', f'repos/{REPOSITORY}/issues/{issue}/comments?per_page=100'])
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise ReporterError('invalid issue comment listing')
        rows = [item for page in pages for item in page]
        if len(rows) > 10_000:
            raise ReporterError('issue comment listing exceeds limit')
        return rows

    def create_comment(self, issue, body):
        if type(issue) is not int or issue < 1 or not isinstance(body, str) or len(body.encode('utf-8')) > 20_000:
            raise ReporterError('invalid issue report')
        return self._call(['--method', 'POST', f'repos/{REPOSITORY}/issues/{issue}/comments', '--input', '-'],
                          json.dumps({'body': body}, separators=(',', ':')).encode())

    def ref_head(self, branch):
        if not isinstance(branch, str) or not re.fullmatch(r'oce-candidate/issue-[1-9][0-9]*-grant-[1-9][0-9]*-attempt-[23]', branch):
            raise ReporterError('invalid candidate ref')
        value = self._call([f'repos/{REPOSITORY}/git/ref/heads/{branch}'])
        if not isinstance(value, dict) or value.get('ref') != 'refs/heads/' + branch:
            raise ReporterError('invalid candidate ref response')
        return (value.get('object') or {}).get('sha')
