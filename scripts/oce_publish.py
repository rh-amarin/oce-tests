#!/usr/bin/env python3
"""Build a result commit from a trusted journal without pushing or merging.

The caller authenticates the journal, Git source and publication base. PR
creation, live authorization, conditional push and merge checks are separate.
"""
import hashlib
import json
import os
import shutil
import subprocess

import oce_candidate
import oce_index

INDEX = 'results/latest.json'
MAX_INDEX = 2_000_000


class PublicationError(ValueError):
    pass


def prepare(repo, publication_base, journal, run_id, repository, action_run, destination):
    if not os.path.isabs(repo) or not os.path.isabs(destination):
        raise PublicationError('absolute repository and destination are required')
    try:
        oce_candidate._commit(repo, publication_base)
        entry = oce_candidate._git(repo, 'ls-tree', '-z', publication_base, '--', INDEX).stdout
        if not entry:
            index = {'version': 1, 'pairs': {}}
        else:
            if not entry.startswith(b'100644 blob ') or not entry.endswith(b'\t' + INDEX.encode() + b'\0'):
                raise PublicationError('existing index is not a regular file')
            size = int(oce_candidate._git(repo, 'cat-file', '-s', publication_base + ':' + INDEX).stdout.strip())
            if size > MAX_INDEX:
                raise PublicationError('existing index exceeds size limit')
            index = json.loads(oce_candidate._git(repo, 'show', publication_base + ':' + INDEX).stdout)
        updated = oce_index.update_from_journal(index, journal, run_id, repository=repository, action_run=action_run)
        if updated == index:
            raise PublicationError('result is already published or superseded')
        run = journal['runs'][run_id]
        attempts = run['attempts']
        final = attempts[-1] if attempts else None
        outcome = ('pass' if final and final['status'] == 'pass' else
                   attempts[0]['status'] if attempts else 'inconclusive')
        parent = final['candidate_sha'] if outcome == 'pass' else publication_base
        if outcome == 'pass' and parent != run['manifest']['inputs']['source_commit']:
            oce_candidate.validate_candidate(repo, run['manifest']['inputs']['source_commit'], parent)
        oce_candidate._commit(repo, parent)
        raw = (json.dumps(updated, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
        if len(raw) > MAX_INDEX:
            raise PublicationError('updated index exceeds size limit')
        os.mkdir(destination, 0o700)
    except (OSError, KeyError, TypeError, ValueError, oce_candidate.CandidateError, oce_index.IndexError) as exc:
        if isinstance(exc, PublicationError):
            raise
        raise PublicationError('publication inputs are invalid') from None
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0',
                'GIT_AUTHOR_NAME': 'OCE workflow', 'GIT_AUTHOR_EMAIL': 'oce-workflow@invalid',
                'GIT_COMMITTER_NAME': 'OCE workflow', 'GIT_COMMITTER_EMAIL': 'oce-workflow@invalid'})
    def run_git(*args, input_bytes=None):
        try:
            result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args], env=env,
                                    input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise PublicationError('publication commit could not be built') from None
        if result.returncode:
            raise PublicationError('publication commit could not be built')
        return result.stdout
    try:
        run_git('clone', '--quiet', '--no-checkout', '--no-hardlinks', '--no-local',
                '--no-recurse-submodules', '--', repo, destination)
        run_git('-C', destination, 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head', repo, parent)
        run_git('-C', destination, 'read-tree', parent)
        blob = run_git('-C', destination, 'hash-object', '-w', '--stdin', input_bytes=raw).decode('ascii').strip()
        run_git('-C', destination, 'update-index', '--add', '--cacheinfo', '100644,' + blob + ',' + INDEX)
        tree = run_git('-C', destination, 'write-tree').decode('ascii').strip()
        result_sha = run_git('-C', destination, 'commit-tree', tree, '-p', parent,
                             input_bytes=b'Record OCE compatibility result\n').decode('ascii').strip()
        run_git('-C', destination, 'update-ref', 'refs/heads/oce-result', result_sha)
        run_git('-C', destination, 'remote', 'remove', 'origin')
    except BaseException:
        shutil.rmtree(destination)
        raise
    return {'result_sha': result_sha, 'source_sha': parent, 'outcome': outcome,
            'index_sha256': hashlib.sha256(raw).hexdigest(), 'index': updated}
