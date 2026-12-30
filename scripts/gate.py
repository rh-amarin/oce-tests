#!/usr/bin/env python3
"""Authorization gate for the OCE install test.

A run is allowed only when all of these are true:
- the item is an open issue (not a pull request);
- it carries the trigger label;
- the latest event that added that label came from a human (not a bot);
- that human has write, maintain or admin permission on the repository.

Usage:
  gate.py --repo OWNER/NAME --issue N            (reads GitHub through `gh api`)
  gate.py --issue-json F --events-json F --permission-json F   (tests)
Prints one JSON line: {"authorized": bool, "reason": str, "actor": str}.
Exit code 0 when authorized, 3 when not, 1 on errors.
Modelled on hosted_dispatch.py gate() in openshift-online/hypershell.
"""
import argparse
import json
import os
import subprocess
import sys
from urllib.parse import quote

LABEL = 'oce/native' if os.getenv('OCE_NATIVE') == 'true' else 'agent/oce-test'


def gh_api(path):
    out = subprocess.run(['gh', 'api', '--paginate', '--slurp', path],
                         check=True, capture_output=True, text=True).stdout
    pages = json.loads(out)
    if pages and isinstance(pages[0], list):
        return [x for page in pages for x in page]
    return pages[0] if pages else {}


def decide(issue, events, permission_of, label=LABEL, merged_results=()):
    """Returns (reason or None, actor login)."""
    if 'pull_request' in issue:
        return 'not an issue', ''
    if issue.get('state') != 'open':
        return f'issue is {issue.get("state")}', ''
    if any(pr.get('merged_at') for pr in merged_results):
        return 'this issue already has a merged result PR; open a new issue for another test', ''
    labels = {(lb.get('name') if isinstance(lb, dict) else lb) for lb in issue.get('labels') or []}
    if {'oce/native', 'agent/oce-test'} <= labels:
        return 'choose only one OCE workflow', ''
    if label == 'oce/native' and merged_results:
        return 'a result PR was already closed for this issue', ''
    if label not in labels:
        return f'{label} is not present', ''
    grants = [e for e in events if e.get('event') == 'labeled'
              and (e.get('label') or {}).get('name') == label]
    if not grants:
        return f'{label} grant event not found', ''
    actor = max(grants, key=lambda e: e.get('id') or 0).get('actor') or {}
    login = actor.get('login') or ''
    if actor.get('type') != 'User' or login.endswith('[bot]'):
        return f'{label} was applied by a non-human account ({login or "unknown"})', login
    perms = ((permission_of(login) or {}).get('user') or {}).get('permissions') or {}
    if not (perms.get('admin') or perms.get('maintain') or perms.get('push')):
        return f'{label} was applied by {login}, who lacks write permission', login
    return None, login


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo')
    ap.add_argument('--issue', type=int)
    ap.add_argument('--label', default=LABEL)
    ap.add_argument('--issue-json')
    ap.add_argument('--events-json')
    ap.add_argument('--permission-json')
    ap.add_argument('--pulls-json')
    a = ap.parse_args()
    try:
        if a.issue_json:
            issue = json.load(open(a.issue_json))
            events = json.load(open(a.events_json))
            perm = json.load(open(a.permission_json))
            permission_of = lambda login: perm.get(login, {})
            merged_results = json.load(open(a.pulls_json)) if a.pulls_json else []
        else:
            if not a.repo or not a.issue:
                ap.error('--repo and --issue are required')
            issue = gh_api(f'repos/{a.repo}/issues/{a.issue}')
            events = gh_api(f'repos/{a.repo}/issues/{a.issue}/events')
            permission_of = lambda login: gh_api(f'repos/{a.repo}/collaborators/{login}/permission')
            owner = a.repo.split('/', 1)[0]
            head = quote(f'{owner}:oce-agent/issue-{a.issue}', safe='')
            merged_results = gh_api(f'repos/{a.repo}/pulls?state=closed&head={head}&per_page=100')
        reason, actor = decide(issue, events, permission_of, a.label, merged_results)
    except Exception as exc:  # report, never guess "authorized"
        print(json.dumps({'authorized': False, 'reason': f'gate error: {exc}', 'actor': ''}))
        return 1
    print(json.dumps({'authorized': reason is None, 'reason': reason or '', 'actor': actor}))
    return 0 if reason is None else 3


if __name__ == '__main__':
    sys.exit(main())
