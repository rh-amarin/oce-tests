#!/usr/bin/env python3
"""Create a deterministic pending-result tree without modifying the checkout.

The caller authenticates the base and journal, and must lease the branch update.
Pending state is never acceptable as final result evidence.
"""
import json
import os
import re
import subprocess
import tempfile

import oce_candidate


class PendingError(ValueError):
    pass


def prepare(repo, base, run_id, issue):
    if not os.path.isabs(repo) or type(issue) is not int or issue < 1:
        raise PendingError('invalid repository or issue')
    if not isinstance(run_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_id):
        raise PendingError('invalid run identifier')
    try:
        oce_candidate._commit(repo, base)
    except (ValueError, OSError):
        raise PendingError('invalid base commit') from None
    path = 'results/pending/issue-' + str(issue) + '.json'
    # Refuse to replace an existing tracked pending file, including symlinks.
    if oce_candidate._git(repo, 'ls-tree', '-z', base, '--', path).stdout:
        raise PendingError('pending file already exists')
    raw = (json.dumps({'issue': issue, 'run_id': run_id, 'state': 'pending', 'version': 1},
                      sort_keys=True, separators=(',', ':')) + '\n').encode()
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0',
                'GIT_AUTHOR_NAME': 'OCE workflow', 'GIT_AUTHOR_EMAIL': 'oce-workflow@invalid',
                'GIT_COMMITTER_NAME': 'OCE workflow', 'GIT_COMMITTER_EMAIL': 'oce-workflow@invalid'})
    with tempfile.TemporaryDirectory(prefix='oce-pending-') as tmp:
        env['GIT_INDEX_FILE'] = os.path.join(tmp, 'index')
        def git(*args, input_bytes=None):
            try:
                result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', repo, *args],
                                        env=env, input=input_bytes, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, timeout=120, check=False)
            except (OSError, subprocess.TimeoutExpired):
                raise PendingError('could not build pending commit') from None
            if result.returncode:
                raise PendingError('could not build pending commit')
            return result.stdout.decode('ascii').strip()
        git('read-tree', base)
        blob = git('hash-object', '-w', '--stdin', input_bytes=raw)
        git('update-index', '--add', '--cacheinfo', '100644,' + blob + ',' + path)
        tree = git('write-tree')
        commit = git('commit-tree', tree, '-p', base, input_bytes=b'Prepare OCE compatibility result\n')
    return {'commit': commit, 'path': path}
