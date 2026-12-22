#!/usr/bin/env python3
"""Normalize and authorize a compatibility-test request without executing it.

The caller must fetch the current issue, complete issue-event history and current
collaborator permissions from GitHub. An event snapshot by itself is not a grant.
"""
import hashlib
import json
import re

LABEL = 'agent/oce-test'
EMPTY = {'', '_no response_', 'none', '-'}
HEADINGS = {
    'oce image channel', 'oce commit', 'envoy version', 'sso users',
    'planted test bug', 'keep the install',
}


class InvalidRequest(ValueError):
    pass


def normalize(body):
    if not isinstance(body, str) or len(body.encode('utf-8')) > 20000:
        raise InvalidRequest('invalid or oversized issue body')
    sections, heading = {}, None
    for line in body.splitlines():
        match = re.fullmatch(r'###\s+(.+?)\s*', line)
        if match:
            heading = match.group(1).strip().lower()
            if heading in sections:
                raise InvalidRequest('duplicate issue form heading')
            if heading not in HEADINGS:
                raise InvalidRequest('unsupported issue form heading')
            sections[heading] = []
        elif heading is None:
            if line.strip():
                raise InvalidRequest('unexpected text outside issue form')
        else:
            sections[heading].append(line)
    if 'oce image channel' not in sections:
        raise InvalidRequest('missing OCE image channel field')
    values = {k: '\n'.join(v).strip() for k, v in sections.items()}
    def value(key):
        v = values.get(key, '')
        return '' if v.lower() in EMPTY else v
    channel = value('oce image channel') or 'latest'
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,31}', channel):
        raise InvalidRequest('invalid OCE image channel')
    # The new request contract supports a version/channel only. Do not silently
    # ignore legacy settings that would change the scope or retain resources.
    for key in ('oce commit', 'envoy version', 'sso users'):
        if value(key):
            raise InvalidRequest('unsupported request field: ' + key)
    for key in ('planted test bug', 'keep the install'):
        if value(key).lower() not in ('', 'no'):
            raise InvalidRequest('unsupported request field: ' + key)
    return {'oce_channel': channel}


def request_hash(request):
    data = json.dumps(request, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return hashlib.sha256(data.encode('ascii')).hexdigest()


def authorize(snapshot, current, events, permission):
    """Return immutable grant and request identity, or raise InvalidRequest.

    snapshot is the GitHub label webhook payload, events is a complete list
    from the issue-events API, and permission is the granting actor's current
    collaborator permission response. Fetch failures must not be passed as data.
    """
    if snapshot.get('action') != 'labeled' or (snapshot.get('label') or {}).get('name') != LABEL:
        raise InvalidRequest('not the authorization label event')
    issue = snapshot.get('issue') or {}
    actor = snapshot.get('sender') or {}
    repo = snapshot.get('repository') or {}
    if issue.get('pull_request') is not None or current.get('pull_request') is not None:
        raise InvalidRequest('pull requests cannot authorize tests')
    if issue.get('state') != 'open' or current.get('state') != 'open':
        raise InvalidRequest('issue is not open')
    if not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in
               (repo.get('id'), issue.get('id'), issue.get('number'), actor.get('id'))):
        raise InvalidRequest('missing stable GitHub identity')
    if current.get('id') != issue['id'] or current.get('number') != issue['number']:
        raise InvalidRequest('issue identity changed')
    if actor.get('type') != 'User' or not actor.get('login') or actor['login'].endswith('[bot]'):
        raise InvalidRequest('granting actor is not a human')
    labels = {(v.get('name') if isinstance(v, dict) else v) for v in current.get('labels', [])}
    if LABEL not in labels:
        raise InvalidRequest('authorization label is absent')
    if (permission.get('user') or {}).get('id') != actor['id']:
        raise InvalidRequest('permission response does not identify granting actor')
    perms = ((permission.get('user') or {}).get('permissions') or {})
    if not any(perms.get(p) is True for p in ('admin', 'maintain', 'push')):
        raise InvalidRequest('granting actor lacks write permission')
    # A webhook does not carry the issue-event ID. Fail closed if its actor and
    # timestamp do not identify exactly one latest active grant.
    grants = [e for e in events if e.get('event') in ('labeled', 'unlabeled')
              and (e.get('label') or {}).get('name') == LABEL]
    if not grants or any(not isinstance(e.get('id'), int) or e['id'] <= 0 for e in grants):
        raise InvalidRequest('incomplete label event history')
    latest = max(grants, key=lambda e: e['id'])
    if latest.get('event') != 'labeled' or (latest.get('actor') or {}).get('id') != actor['id']:
        raise InvalidRequest('event is not the latest active grant')
    timestamp = snapshot.get('issue', {}).get('updated_at')
    if not timestamp or latest.get('created_at') != timestamp:
        raise InvalidRequest('label event cannot be uniquely matched to webhook')
    matches = [e for e in grants if e.get('event') == 'labeled'
               and (e.get('actor') or {}).get('id') == actor['id'] and e.get('created_at') == timestamp]
    if len(matches) != 1 or matches[0]['id'] != latest['id']:
        raise InvalidRequest('ambiguous label grant')
    before, now = normalize(issue.get('body')), normalize(current.get('body'))
    if before != now:
        raise InvalidRequest('request changed after authorization')
    return {'repository_id': repo['id'], 'issue_id': issue['id'], 'issue_number': issue['number'],
            'grant_id': latest['id'], 'actor_id': actor['id'],
            'request': before, 'request_sha256': request_hash(before)}


def revalidate(grant, current, events, permission, repository_id):
    """Recheck an accepted grant against current authoritative GitHub records."""
    if not isinstance(grant, dict) or type(repository_id) is not int or grant.get('repository_id') != repository_id:
        raise InvalidRequest('repository identity changed')
    if not isinstance(current, dict) or current.get('pull_request') is not None or current.get('state') != 'open':
        raise InvalidRequest('issue is not open')
    if current.get('id') != grant.get('issue_id') or current.get('number') != grant.get('issue_number'):
        raise InvalidRequest('issue identity changed')
    labels = {(x.get('name') if isinstance(x, dict) else x) for x in current.get('labels', [])}
    if LABEL not in labels:
        raise InvalidRequest('authorization label is absent')
    if not isinstance(events, list):
        raise InvalidRequest('label history is unavailable')
    changes = [e for e in events if isinstance(e, dict) and e.get('event') in ('labeled', 'unlabeled')
               and (e.get('label') or {}).get('name') == LABEL]
    if not changes or any(type(e.get('id')) is not int or e['id'] <= 0 for e in changes):
        raise InvalidRequest('label history is incomplete')
    latest = max(changes, key=lambda e: e['id'])
    actor = latest.get('actor') or {}
    if (latest.get('event') != 'labeled' or latest['id'] != grant.get('grant_id') or
            actor.get('id') != grant.get('actor_id') or actor.get('type') != 'User' or
            not isinstance(actor.get('login'), str) or not actor['login'] or actor['login'].endswith('[bot]')):
        raise InvalidRequest('authorization grant changed')
    user = (permission or {}).get('user') or {}
    perms = user.get('permissions') or {}
    if user.get('id') != grant.get('actor_id') or not any(perms.get(p) is True for p in ('admin', 'maintain', 'push')):
        raise InvalidRequest('granting actor no longer has write permission')
    request = normalize(current.get('body'))
    if request != grant.get('request') or request_hash(request) != grant.get('request_sha256'):
        raise InvalidRequest('authorized request changed')
    return True
