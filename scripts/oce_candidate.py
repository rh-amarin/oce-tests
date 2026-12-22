#!/usr/bin/env python3
"""Validate an immutable installer candidate against a protected source commit.

This inspects Git objects only. It never executes candidate code and does not
establish that a permitted script is safe; execution still requires the
restricted test environment and independent protected verification.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys

SHA = re.compile(r'^[0-9a-f]{40,64}$')
ALLOWED = {b'install-oce.sh'}
MAX_SCRIPT_BYTES = 500_000


class CandidateError(ValueError):
    pass


def _git(repo, *args, allow_difference=False):
    try:
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0'})
        result = subprocess.run(['git', '-C', repo, *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=30, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise CandidateError('could not inspect Git objects') from None
    if result.returncode and not (allow_difference and result.returncode == 1):
        raise CandidateError('could not inspect Git objects')
    return result


def _commit(repo, sha):
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise CandidateError('invalid commit identity')
    resolved = _git(repo, 'rev-parse', '--verify', sha + '^{commit}').stdout.decode('ascii').strip()
    if resolved != sha:
        raise CandidateError('commit identity mismatch')


def validate_candidate(repo, base_sha, candidate_sha):
    """Return source identities for a single-file, descendant candidate.

    repo must be a trusted object database; caller must resolve and authenticate
    base_sha and candidate_sha before invoking this function.
    """
    _commit(repo, base_sha)
    _commit(repo, candidate_sha)
    ancestor = _git(repo, 'merge-base', '--is-ancestor', base_sha, candidate_sha, allow_difference=True)
    if ancestor.returncode:
        raise CandidateError('candidate does not descend from protected base')
    changed = _git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                   '--name-only', '-z', base_sha, candidate_sha, '--').stdout
    paths = {part for part in changed.split(b'\0') if part}
    if paths != ALLOWED:
        raise CandidateError('candidate must change only the installer')
    # Reject symlinks, submodules, executable-bit changes and file deletion.
    for sha in (base_sha, candidate_sha):
        entry = _git(repo, 'ls-tree', '-z', sha, '--', 'install-oce.sh').stdout
        # Preserve whichever regular-file mode the protected base uses, but
        # compare the full modes below to forbid mode changes.
        if not (entry.startswith(b'100644 blob ') or entry.startswith(b'100755 blob ')) or not entry.endswith(b'\tinstall-oce.sh\0'):
            raise CandidateError('installer must be a regular file')
    base_entry = _git(repo, 'ls-tree', '-z', base_sha, '--', 'install-oce.sh').stdout
    candidate_entry = _git(repo, 'ls-tree', '-z', candidate_sha, '--', 'install-oce.sh').stdout
    if base_entry[:6] != candidate_entry[:6]:
        raise CandidateError('installer mode changed')
    size = int(_git(repo, 'cat-file', '-s', candidate_sha + ':install-oce.sh').stdout.strip())
    if size > MAX_SCRIPT_BYTES:
        raise CandidateError('installer exceeds size limit')
    blob = _git(repo, 'rev-parse', '--verify', candidate_sha + ':install-oce.sh').stdout.decode('ascii').strip()
    if not SHA.fullmatch(blob):
        raise CandidateError('invalid installer blob identity')
    content = _git(repo, 'cat-file', 'blob', candidate_sha + ':install-oce.sh').stdout
    if len(content) != size:
        raise CandidateError('installer blob length changed')
    return {'base_sha': base_sha, 'candidate_sha': candidate_sha, 'installer_blob': blob,
            'installer_sha256': hashlib.sha256(content).hexdigest()}


def source_identity(repo, base_sha, candidate_sha):
    """Return a baseline or validated installer-only candidate identity."""
    if base_sha != candidate_sha:
        return validate_candidate(repo, base_sha, candidate_sha)
    _commit(repo, base_sha)
    entry = _git(repo, 'ls-tree', '-z', base_sha, '--', 'install-oce.sh').stdout
    if not (entry.startswith(b'100644 blob ') or entry.startswith(b'100755 blob ')) or not entry.endswith(b'\tinstall-oce.sh\0'):
        raise CandidateError('installer must be a regular file')
    size = int(_git(repo, 'cat-file', '-s', base_sha + ':install-oce.sh').stdout.strip())
    if size > MAX_SCRIPT_BYTES:
        raise CandidateError('installer exceeds size limit')
    blob = _git(repo, 'rev-parse', '--verify', base_sha + ':install-oce.sh').stdout.decode('ascii').strip()
    content = _git(repo, 'cat-file', 'blob', base_sha + ':install-oce.sh').stdout
    if not SHA.fullmatch(blob) or len(content) != size:
        raise CandidateError('installer blob identity is invalid')
    return {'base_sha': base_sha, 'candidate_sha': candidate_sha, 'installer_blob': blob,
            'installer_sha256': hashlib.sha256(content).hexdigest()}


def materialize_candidate(repo, base_sha, candidate_sha, destination):
    """Materialize the verified Git tree into a new isolated local checkout.

    This creates files only; it does not run the installer. destination must be
    under a trusted, private runner directory and must not already exist.
    """
    if not os.path.isabs(repo) or not os.path.isabs(destination):
        raise CandidateError('repository and destination must be absolute')
    identity = source_identity(repo, base_sha, candidate_sha)
    try:
        os.mkdir(destination, 0o700)
    except OSError:
        raise CandidateError('candidate destination already exists or is inaccessible') from None
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0',
                'GIT_LFS_SKIP_SMUDGE': '1'})
    def run(*args):
        try:
            result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args],
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise CandidateError('candidate checkout failed') from None
        if result.returncode:
            raise CandidateError('candidate checkout failed')
        return result.stdout
    try:
        run('clone', '--quiet', '--no-checkout', '--no-hardlinks', '--no-local',
            '--no-recurse-submodules', '--', repo, destination)
        # The candidate can be reachable only through FETCH_HEAD in the
        # protected checkout, not a local branch cloned by default.
        run('-C', destination, 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head', repo, candidate_sha)
        run('-C', destination, 'checkout', '--quiet', '--detach', candidate_sha)
        run('-C', destination, 'remote', 'remove', 'origin')
        head = run('-C', destination, 'rev-parse', '--verify', 'HEAD^{commit}').decode('ascii').strip()
        blob = run('-C', destination, 'hash-object', '--no-filters', '--', 'install-oce.sh').decode('ascii').strip()
        if (head != candidate_sha or blob != identity['installer_blob'] or
                run('-C', destination, 'status', '--porcelain', '--untracked-files=all')):
            raise CandidateError('candidate checkout does not match the verified commit')
    except BaseException:
        shutil.rmtree(destination)
        raise
    return identity


def main():
    if len(sys.argv) != 5:
        print('usage: oce_candidate.py REPO BASE CANDIDATE DESTINATION', file=sys.stderr)
        return 2
    try:
        materialize_candidate(*sys.argv[1:])
    except (CandidateError, OSError):
        print('candidate could not be validated or materialized', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
