#!/usr/bin/env python3
"""Read and validate a GitHub issue label event for the shadow intake.

This command is read-only. It does not record a grant or authorize a worker.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# -I omits the script directory; this module is loaded from the protected checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_request

REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
LOGIN = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$')


class IntakeError(ValueError):
    pass


def github(path):
    try:
        result = subprocess.run(['gh', 'api', '--paginate', '--slurp', path], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=60, check=False)
        if result.returncode:
            raise IntakeError('GitHub API request failed')
        pages = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise IntakeError('GitHub API request failed') from None
    if not isinstance(pages, list) or not pages:
        raise IntakeError('GitHub API returned no data')
    if all(isinstance(page, list) for page in pages):
        return [item for page in pages for item in page]
    if len(pages) == 1 and isinstance(pages[0], dict):
        return pages[0]
    raise IntakeError('GitHub API returned an unexpected response')


def inspect(snapshot, repo, read=github):
    if not isinstance(snapshot, dict) or not isinstance(repo, str) or not REPO.fullmatch(repo):
        raise IntakeError('invalid event or repository')
    event_repo = (snapshot.get('repository') or {}).get('full_name')
    if not isinstance(event_repo, str) or event_repo.lower() != repo.lower():
        raise IntakeError('event repository mismatch')
    issue = snapshot.get('issue') or {}
    number = issue.get('number')
    login = (snapshot.get('sender') or {}).get('login')
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise IntakeError('invalid issue number')
    if not isinstance(login, str) or not LOGIN.fullmatch(login):
        raise IntakeError('invalid actor login')
    live = read(f'repos/{repo}/issues/{number}')
    events = read(f'repos/{repo}/issues/{number}/events')
    permission = read(f'repos/{repo}/collaborators/{login}/permission')
    if not isinstance(live, dict) or not isinstance(events, list) or not isinstance(permission, dict):
        raise IntakeError('unexpected GitHub response')
    try:
        return oce_request.authorize(snapshot, live, events, permission)
    except oce_request.InvalidRequest as exc:
        raise IntakeError(str(exc)) from None


def revalidate(grant, repo, read=github):
    """Fetch current GitHub records and recheck a previously accepted grant."""
    if not isinstance(repo, str) or not REPO.fullmatch(repo) or not isinstance(grant, dict):
        raise IntakeError('invalid repository or grant')
    number = grant.get('issue_number')
    if type(number) is not int or number < 1:
        raise IntakeError('invalid issue number')
    repository = read(f'repos/{repo}')
    issue = read(f'repos/{repo}/issues/{number}')
    events = read(f'repos/{repo}/issues/{number}/events')
    if not isinstance(repository, dict) or not isinstance(issue, dict) or not isinstance(events, list):
        raise IntakeError('unexpected GitHub response')
    matches = [event for event in events if isinstance(event, dict) and event.get('id') == grant.get('grant_id')]
    if len(matches) != 1:
        raise IntakeError('authorization event is unavailable or ambiguous')
    actor = matches[0].get('actor') or {}
    login = actor.get('login')
    if actor.get('id') != grant.get('actor_id') or not isinstance(login, str) or not LOGIN.fullmatch(login):
        raise IntakeError('granting actor identity changed')
    permission = read(f'repos/{repo}/collaborators/{login}/permission')
    try:
        return oce_request.revalidate(grant, issue, events, permission, repository.get('id'))
    except (oce_request.InvalidRequest, AttributeError, TypeError) as exc:
        raise IntakeError('grant is no longer authorized') from exc


def main():
    try:
        path = os.environ['GITHUB_EVENT_PATH']
        repo = os.environ['GITHUB_REPOSITORY']
        with open(path, encoding='utf-8') as event_file:
            snapshot = json.load(event_file)
        result = inspect(snapshot, repo)
    except (KeyError, OSError, ValueError, IntakeError):
        # Avoid echoing raw GitHub responses or issue text into public logs.
        print('Shadow intake did not accept the event; inspect configuration and authorization.', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
