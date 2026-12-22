#!/usr/bin/env python3
"""Fail-closed preflight for an independently protected GitHub merge gate.

This validates authenticated GitHub API snapshots. It does not create checks,
confirm branch-protection configuration, authenticate journal evidence, or
merge a PR. Those operations and the final race-free gate remain mandatory.
"""
import re

SHA = re.compile(r'^[0-9a-f]{40,64}$')
REPOSITORY = 'rh-amarin/oce-tests'


class GateError(ValueError):
    pass


def preflight(pr, *, issue, expected_head, expected_base, app_author_id,
              required_checks, check_runs, authorized):
    if authorized is not True:
        raise GateError('live issue authorization is required')
    if type(issue) is not int or issue < 1 or type(app_author_id) is not int or app_author_id < 1:
        raise GateError('invalid issue or app identity')
    if not all(isinstance(s, str) and SHA.fullmatch(s) for s in (expected_head, expected_base)):
        raise GateError('invalid commit identity')
    if not isinstance(pr, dict):
        raise GateError('invalid pull request')
    head, base = pr.get('head') or {}, pr.get('base') or {}
    if (pr.get('state') != 'open' or pr.get('draft') is not False or
        pr.get('merged') is not False or (pr.get('user') or {}).get('id') != app_author_id or
        head.get('ref') != 'oce-agent/issue-' + str(issue) or head.get('sha') != expected_head or
        (head.get('repo') or {}).get('full_name', '').lower() != REPOSITORY or
        base.get('ref') != 'main' or base.get('sha') != expected_base or
        (base.get('repo') or {}).get('full_name', '').lower() != REPOSITORY or
        pr.get('mergeable') is not True):
        raise GateError('pull request is not at the expected ready head and base')
    if not isinstance(required_checks, dict) or not required_checks:
        raise GateError('app-bound required checks must be configured')
    if any(not isinstance(name, str) or not name or type(app) is not int or app < 1
           for name, app in required_checks.items()):
        raise GateError('invalid required check configuration')
    if not isinstance(check_runs, list):
        raise GateError('complete check-run list required')
    latest = {}
    for check in check_runs:
        if not isinstance(check, dict):
            raise GateError('invalid check run')
        name = check.get('name')
        if name not in required_checks:
            continue
        app = check.get('app') or {}
        if app.get('id') != required_checks[name] or check.get('head_sha') != expected_head:
            continue
        check_id = check.get('id')
        if type(check_id) is not int or check_id < 1:
            raise GateError('invalid check-run identity')
        if name not in latest or check_id > latest[name]['id']:
            latest[name] = check
    if set(latest) != set(required_checks):
        raise GateError('required check missing')
    if any(run.get('status') != 'completed' or run.get('conclusion') != 'success' for run in latest.values()):
        raise GateError('required check has not passed')
    return True
