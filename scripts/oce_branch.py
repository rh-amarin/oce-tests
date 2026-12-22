#!/usr/bin/env python3
"""Conditionally push an OCE issue branch, never the default branch.

The caller authenticates the proposed commit and current authorization before
calling. A failed or timed-out push may have succeeded and must be reconciled.
"""
import os
import re
import subprocess
from urllib.parse import urlsplit

SHA = re.compile(r'^[0-9a-f]{40,64}$')


class BranchError(ValueError):
    pass


def push(repo, remote, issue, commit, expected_head, askpass=None):
    if not os.path.isabs(repo) or type(issue) is not int or issue < 1:
        raise BranchError('invalid repository or issue')
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise BranchError('invalid commit')
    if expected_head is not None and (not isinstance(expected_head, str) or not SHA.fullmatch(expected_head)):
        raise BranchError('invalid expected branch head')
    if not isinstance(remote, str) or not remote or remote.startswith('-') or any(c in remote for c in '\n\r\x00'):
        raise BranchError('invalid remote')
    parsed = urlsplit(remote)
    if parsed.scheme and (parsed.scheme != 'https' or parsed.username or parsed.password):
        raise BranchError('remote credentials are not allowed')
    if askpass is not None and (not isinstance(askpass, str) or not os.path.isabs(askpass)):
        raise BranchError('invalid credential helper')
    ref = 'refs/heads/oce-agent/issue-' + str(issue)
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0'})
    if askpass is not None:
        env['GIT_ASKPASS'] = askpass
    try:
        proc = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', repo, 'push', '--quiet',
                               '--force-with-lease=' + ref + ':' + (expected_head or ''), remote, commit + ':' + ref],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise BranchError('branch update outcome requires reconciliation') from None
    if proc.returncode:
        raise BranchError('branch update failed or requires reconciliation')
    return ref
