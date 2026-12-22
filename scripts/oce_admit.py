#!/usr/bin/env python3
"""Admit an authorized issue event into the protected Git-ref journal.

This component records requests only. It never launches a test, opens a PR, or
changes an issue. The journal ref and credential must be restricted to the
trusted controller before the disabled-by-default Actions job is enabled.
"""
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator
import oce_intake
import oce_ref_store

REPOSITORY = 'rh-amarin/oce-tests'
REMOTE = 'https://github.com/rh-amarin/oce-tests.git'


def admit(snapshot, repository, store, read=oce_intake.github):
    if not isinstance(repository, str) or repository.lower() != REPOSITORY:
        raise oce_intake.IntakeError('unexpected repository')
    grant = oce_intake.inspect(snapshot, repository, read)
    run_id = f"issue-{grant['issue_id']}-grant-{grant['grant_id']}"
    _, state = oce_coordinator.transact(store, oce_coordinator.accept, run_id, grant)
    return {'run_id': run_id, 'sequence': state['runs'][run_id]['sequence']}


def main():
    store = None
    try:
        repo = os.environ['GITHUB_REPOSITORY']
        token_path = Path(os.environ['OCE_JOURNAL_TOKEN_FILE'])
        if not token_path.is_absolute() or token_path.is_symlink() or not token_path.is_file() or token_path.stat().st_size == 0:
            raise ValueError('journal credential is unavailable')
        with open(os.environ['GITHUB_EVENT_PATH'], encoding='utf-8') as event_file:
            snapshot = json.load(event_file)
        with tempfile.TemporaryDirectory(prefix='oce-askpass-') as tmp:
            askpass = Path(tmp) / 'askpass'
            askpass.write_text('#!/bin/sh\ncase "$1" in\n*Username*) printf x-access-token;;\n*Password*) cat "$OCE_JOURNAL_TOKEN_FILE";;\n*) exit 1;;\nesac\n', encoding='utf-8')
            askpass.chmod(0o700)
            store = oce_ref_store.RefStore(REMOTE, askpass=str(askpass))
            result = admit(snapshot, repo, store)
    except (KeyError, OSError, ValueError, oce_ref_store.StoreError, oce_coordinator.CoordinationError):
        # Never print tokens, the issue body, raw API errors or Git stderr.
        print('Issue admission failed; no test was started.', file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
