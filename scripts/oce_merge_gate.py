#!/usr/bin/env python3
"""Merge-tree checks for a trusted OCE publication controller.

This module does not authenticate evidence or GitHub checks. The protected
caller must establish evidence authenticity, live authorization, PR ownership,
required-check origin, and head/base freshness before applying this check.
"""
import json
import os
import re
import subprocess

SHA = re.compile(r'^[0-9a-f]{40,64}$')
INDEX_PATH = 'results/latest.json'


class GateError(ValueError):
    pass


def _git(repo, *args, allow_difference=False):
    try:
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0'})
        result = subprocess.run(['git', '-C', repo, *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=30, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise GateError('could not inspect Git tree') from None
    if result.returncode and not (allow_difference and result.returncode == 1):
        raise GateError('could not inspect Git tree')
    return result


def _commit(repo, sha):
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise GateError('invalid commit identity')
    resolved = _git(repo, 'rev-parse', '--verify', sha + '^{commit}').stdout.decode('ascii').strip()
    if resolved != sha:
        raise GateError('commit identity mismatch')


def validate_merge_tree(repo, base_sha, merge_sha, tested_sha, outcome, evidence_authenticated, expected_index):
    """Check final tree against trusted evidence; return the publication class.

    evidence_authenticated is an explicit assertion by the trusted caller, not
    authentication itself. Do not expose this function directly to PR inputs.
    """
    if evidence_authenticated is not True:
        raise GateError('evidence has not been authenticated')
    if not isinstance(expected_index, dict):
        raise GateError('trusted expected index is required')
    if outcome not in ('pass', 'fail', 'inconclusive'):
        raise GateError('invalid outcome')
    for sha in (base_sha, merge_sha, tested_sha):
        _commit(repo, sha)
    changed = _git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                   '--name-only', '-z', base_sha, merge_sha, '--').stdout
    paths = {part for part in changed.split(b'\0') if part}
    index = INDEX_PATH.encode('ascii')
    if index not in paths:
        raise GateError('result index is not updated')
    entry = _git(repo, 'ls-tree', '-z', merge_sha, '--', INDEX_PATH).stdout
    if not entry.startswith(b'100644 blob ') or not entry.endswith(b'\t' + index + b'\0'):
        raise GateError('result index must be a regular file')
    try:
        expected = (json.dumps(expected_index, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
    except (TypeError, ValueError):
        raise GateError('trusted expected index is invalid') from None
    if len(expected) > 2_000_000:
        raise GateError('trusted expected index exceeds the size limit')
    size = int(_git(repo, 'cat-file', '-s', merge_sha + ':' + INDEX_PATH).stdout.strip())
    if size != len(expected) or _git(repo, 'show', merge_sha + ':' + INDEX_PATH).stdout != expected:
        raise GateError('result index does not match the trusted journal')
    if outcome != 'pass':
        if paths != {index}:
            raise GateError('non-passing result PR contains other changes')
        return 'index-only'
    # Compare every tracked path, excluding only the generated index. This checks
    # the proposed combined merge tree, not just the PR head against an old base.
    diff = _git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--quiet', tested_sha, merge_sha,
                '--', '.', ':(exclude)' + INDEX_PATH, allow_difference=True)
    if diff.returncode:
        raise GateError('merge tree does not match the tested source')
    return 'verified-pass'
