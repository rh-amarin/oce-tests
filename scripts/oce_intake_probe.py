#!/usr/bin/env python3
"""Read-only GitHub Actions probe using an existing issue and synthetic event.

This reconstructs a label event from API history. It cannot prove the original
webhook payload or authorize a worker. It never writes issues or cluster state.
"""
import copy
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_intake
import oce_request

REPOSITORY = 'rh-amarin/oce-tests'


def probe(repo, number, read=oce_intake.github):
    if repo != REPOSITORY or type(number) is not int or number < 1:
        raise oce_intake.IntakeError('invalid probe target')
    repository = read(f'repos/{REPOSITORY}')
    issue = read(f'repos/{REPOSITORY}/issues/{number}')
    events = read(f'repos/{REPOSITORY}/issues/{number}/events')
    if not isinstance(repository, dict) or not isinstance(issue, dict) or not isinstance(events, list):
        raise oce_intake.IntakeError('invalid GitHub response')
    labels = [e for e in events if isinstance(e, dict) and e.get('event') in ('labeled', 'unlabeled')
              and (e.get('label') or {}).get('name') == oce_request.LABEL and type(e.get('id')) is int]
    if not labels:
        raise oce_intake.IntakeError('no grant history')
    latest = max(labels, key=lambda x: x['id'])
    if latest.get('event') != 'labeled':
        raise oce_intake.IntakeError('no active grant')
    synthetic = copy.deepcopy(issue)
    synthetic['updated_at'] = latest.get('created_at')
    snapshot = {'action': 'labeled', 'label': {'name': oce_request.LABEL}, 'issue': synthetic,
                'repository': repository, 'sender': latest.get('actor')}
    grant = oce_intake.inspect(snapshot, repo, read)
    oce_intake.revalidate(grant, repo, read)
    return {'issue': number, 'result': 'accepted', 'synthetic_webhook': True}


def main():
    try:
        raw = os.environ['OCE_PROBE_ISSUE']
        if not raw.isascii() or not raw.isdigit() or raw.startswith('0') or len(raw) > 10:
            raise ValueError('invalid issue')
        result = probe(os.environ['GITHUB_REPOSITORY'], int(raw))
    except (KeyError, ValueError, OSError):
        print('Read-only intake probe did not accept the request.', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
