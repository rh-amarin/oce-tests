#!/usr/bin/env python3
"""Create or find the one trusted draft PR for an OCE compatibility run.

The caller authenticates the app, pushes the expected branch under a compare-
and-swap guard, and verifies authorization before invoking this component.
"""
import json
import re
import subprocess

REPOSITORY = 'rh-amarin/oce-tests'
RUN = re.compile(r'^issue-[1-9][0-9]*-grant-[1-9][0-9]*$')


class PullRequestError(ValueError):
    pass


def _branch(issue):
    if type(issue) is not int or issue < 1:
        raise PullRequestError('invalid issue identity')
    return 'oce-agent/issue-' + str(issue)


def _verify(pr, branch, marker, author_id):
    if not isinstance(pr, dict) or type(pr.get('number')) is not int or pr['number'] < 1:
        raise PullRequestError('invalid pull request response')
    head, base = pr.get('head') or {}, pr.get('base') or {}
    if (pr.get('state') != 'open' or pr.get('draft') is not True or
            (pr.get('user') or {}).get('id') != author_id or
            head.get('ref') != branch or (head.get('repo') or {}).get('full_name', '').lower() != REPOSITORY or
            base.get('ref') != 'main' or (base.get('repo') or {}).get('full_name', '').lower() != REPOSITORY or
            not isinstance(pr.get('body'), str) or marker not in pr['body']):
        raise PullRequestError('pull request identity does not match the authorized run')
    return {'number': pr['number'], 'branch': branch}


def ensure(api, issue, run_id, author_id):
    """Find or create exactly one draft PR; unknown outcomes require reconciliation."""
    branch = _branch(issue)
    if not isinstance(run_id, str) or not RUN.fullmatch(run_id) or type(author_id) is not int or author_id < 1:
        raise PullRequestError('invalid run or app author identity')
    marker = '<!-- oce-run:' + run_id + ' -->'
    try:
        existing = api.find_open(REPOSITORY, branch, 'main')
    except Exception:
        raise PullRequestError('could not query pull requests') from None
    if not isinstance(existing, list) or len(existing) > 1:
        raise PullRequestError('pull request lookup is ambiguous')
    if existing:
        return _verify(existing[0], branch, marker, author_id)
    body = marker + '\n\nCompatibility test requested in #' + str(issue) + '. Results are pending.\n'
    try:
        created = api.create(REPOSITORY, {'title': 'test(oce): compatibility run for issue #' + str(issue),
                                         'head': branch, 'base': 'main', 'body': body, 'draft': True})
    except Exception:
        # Never blindly retry a create that may have succeeded.
        raise PullRequestError('pull request creation outcome requires reconciliation') from None
    return _verify(created, branch, marker, author_id)


class GhClient:
    def _call(self, args, data=None):
        try:
            proc = subprocess.run(['gh', 'api', *args], input=data, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=60, check=False)
            if proc.returncode:
                raise PullRequestError('GitHub API request failed')
            return json.loads(proc.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise PullRequestError('GitHub API request failed') from None

    def find_open(self, repo, branch, base):
        if repo != REPOSITORY or branch != _branch(int(branch.rsplit('-', 1)[-1])) or base != 'main':
            raise PullRequestError('unexpected pull request query')
        pages = self._call(['--paginate', '--slurp', f'repos/{REPOSITORY}/pulls?state=open&head=rh-amarin:{branch}&base=main'])
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise PullRequestError('invalid pull request lookup')
        return [pr for page in pages for pr in page]

    def create(self, repo, body):
        if repo != REPOSITORY:
            raise PullRequestError('unexpected repository')
        return self._call(['--method', 'POST', f'repos/{REPOSITORY}/pulls', '--input', '-'],
                          json.dumps(body, separators=(',', ':')).encode())
