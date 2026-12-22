#!/usr/bin/env python3
"""Convert a Fullsend patch into an isolated immutable candidate Git commit.

This never executes candidate code. The returned commit is not a test result.
"""
import os
from pathlib import Path
import shutil
import subprocess

import oce_candidate

MAX_PATCH_BYTES = 60_000


class PatchError(ValueError):
    pass


def prepare(repo, base_sha, result, destination):
    if not os.path.isabs(repo) or not os.path.isabs(destination):
        raise PatchError('absolute repository and destination are required')
    if not isinstance(result, dict) or result.get('cause') != 'script':
        raise PatchError('only a script diagnosis can produce a candidate')
    patch = result.get('patch')
    if not isinstance(patch, str) or not patch.strip() or '\x00' in patch:
        raise PatchError('patch is empty or invalid')
    data = patch.encode('utf-8')
    if len(data) > MAX_PATCH_BYTES:
        raise PatchError('patch exceeds the size limit')
    try:
        oce_candidate._commit(repo, base_sha)
        os.mkdir(destination, 0o700)
    except (OSError, oce_candidate.CandidateError):
        raise PatchError('protected base or destination is invalid') from None
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0',
                'GIT_AUTHOR_NAME': 'OCE workflow', 'GIT_AUTHOR_EMAIL': 'oce-workflow@invalid',
                'GIT_COMMITTER_NAME': 'OCE workflow', 'GIT_COMMITTER_EMAIL': 'oce-workflow@invalid'})
    def run(*args, input_bytes=None):
        try:
            proc = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args], env=env,
                                  input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise PatchError('candidate construction failed') from None
        if proc.returncode:
            raise PatchError('candidate construction failed')
        return proc.stdout
    try:
        run('clone', '--quiet', '--no-checkout', '--no-hardlinks', '--no-local',
            '--no-recurse-submodules', '--', repo, destination)
        run('-C', destination, 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head', repo, base_sha)
        run('-C', destination, 'read-tree', base_sha)
        run('-C', destination, 'apply', '--cached', '--check', '--whitespace=nowarn', '-', input_bytes=data)
        run('-C', destination, 'apply', '--cached', '--whitespace=nowarn', '-', input_bytes=data)
        tree = run('-C', destination, 'write-tree').decode('ascii').strip()
        sha = run('-C', destination, 'commit-tree', tree, '-p', base_sha,
                  input_bytes=b'Propose OCE installer repair\n').decode('ascii').strip()
        run('-C', destination, 'update-ref', 'refs/heads/oce-candidate', sha)
        identity = oce_candidate.validate_candidate(destination, base_sha, sha)
        run('-C', destination, 'remote', 'remove', 'origin')
    except BaseException as exc:
        shutil.rmtree(destination)
        if isinstance(exc, oce_candidate.CandidateError):
            raise PatchError('patch changes an unapproved path or mode') from None
        raise
    return identity
