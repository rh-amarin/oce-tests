#!/usr/bin/env python3
"""GitHub Actions entry point for the disabled-by-default issue reporter.

The caller must protect the main-branch workflow, journal ref and App secrets.
This command checks exact PR, journal and Git identities before commenting.
"""
import copy
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_coordinator as journal
import oce_intake
import oce_issue_reporter
import oce_manifest
import oce_ref_store

REPOSITORY = 'rh-amarin/oce-tests'
REMOTE = 'https://github.com/rh-amarin/oce-tests.git'
BOT_ID = 370275005
MARKER = re.compile(r'<!-- oce-run:(issue-[1-9][0-9]*-grant-[1-9][0-9]*) -->')
BRANCH = re.compile(r'^oce-candidate/issue-[1-9][0-9]*-grant-[1-9][0-9]*-attempt-[23]$')


class ActionError(ValueError):
    pass


def run_id_for(pr, number):
    if not isinstance(pr, dict) or type(number) is not int or number < 1 or pr.get('number') != number:
        raise ActionError('invalid pull request')
    body = pr.get('body')
    if not isinstance(body, str) or len(body.encode('utf-8')) > 100_000:
        raise ActionError('invalid pull request marker')
    matches = MARKER.findall(body)
    if len(matches) != 1:
        raise ActionError('pull request marker is missing or ambiguous')
    return matches[0]


def observe_merge(repo, store, run_id, pr, *, app_author_id, authorize):
    """Record an authenticated merged PR even if the close event wins the race."""
    try:
        _, state = store.read()
        run = state['runs'][run_id]
        if run.get('state') in ('finalizing', 'complete'):
            return state
        if run.get('state') != 'awaiting_merge' or authorize(run['grant']) is not True:
            raise ValueError
        merge = pr['merge_commit_sha']
        trial = copy.deepcopy(state)
        trial['runs'][run_id]['state'] = 'finalizing'
        trial['runs'][run_id]['merge_sha'] = merge
        oce_issue_reporter.verify_merge(repo, trial, run_id, pr, app_author_id)
        _, state = journal.transact(store, journal.record_merge, run_id, run['pr']['number'],
                                    run['publication']['result_sha'], merge)
        return state
    except (KeyError, AttributeError, TypeError, ValueError, journal.CoordinationError,
            oce_issue_reporter.ReporterError):
        raise ActionError('merged result could not be observed safely') from None


def fetch_candidate(repo, state, run_id, api, askpass):
    """Fetch only the journal-bound failed candidate, with two ref reads."""
    try:
        run = state['runs'][run_id]
        attempts = run['attempts']
        if not attempts or attempts[-1]['status'] == 'pass':
            return
        manifest = oce_manifest.validate(run['manifest']['inputs'])
        candidate = attempts[-1]['candidate_sha']
        if candidate == manifest['source_commit']:
            return
        ordinal = len(attempts)
        record = run['candidates'][str(ordinal)]
        branch = record['branch']
        if (record.get('state') != 'ready' or record.get('ordinal') != ordinal or
                record.get('candidate_sha') != candidate or not isinstance(candidate, str) or
                not oce_manifest.SHA.fullmatch(candidate) or not isinstance(branch, str) or not BRANCH.fullmatch(branch) or
                api.ref_head(branch) != candidate):
            raise ValueError
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_NO_REPLACE_OBJECTS': '1',
                    'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': askpass})
        proc = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', repo, 'fetch', '--quiet',
                               '--no-tags', '--no-write-fetch-head', REMOTE, 'refs/heads/' + branch],
                              env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=120, check=False)
        if proc.returncode or api.ref_head(branch) != candidate:
            raise ValueError
    except (KeyError, AttributeError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        raise ActionError('candidate ref could not be authenticated') from None


def main():
    store = None
    try:
        if os.environ['GITHUB_REPOSITORY'].lower() != REPOSITORY:
            raise ValueError
        repo = os.environ['GITHUB_WORKSPACE']
        if not os.path.isabs(repo):
            raise ValueError
        number_text = os.environ['OCE_PR_NUMBER']
        if not re.fullmatch(r'[1-9][0-9]{0,12}', number_text):
            raise ValueError
        path = Path(os.environ['OCE_JOURNAL_TOKEN_FILE'])
        info = path.lstat()
        if (not path.is_absolute() or path.is_symlink() or not stat.S_ISREG(info.st_mode) or
                info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077 or not 1 <= info.st_size <= 16_000):
            raise ValueError
        token = path.read_text(encoding='utf-8').strip()
        if not token or any(char in token for char in '\r\n\x00'):
            raise ValueError
        os.environ['GH_TOKEN'] = token
        api = oce_issue_reporter.GhClient()
        number = int(number_text)
        pr = api.pull(number)
        run_id = run_id_for(pr, number)
        with tempfile.TemporaryDirectory(prefix='oce-report-auth-') as tmp:
            askpass = Path(tmp) / 'askpass'
            askpass.write_text('#!/bin/sh\ncase "$1" in\n*Username*) printf x-access-token;;\n*Password*) cat "$OCE_JOURNAL_TOKEN_FILE";;\n*) exit 1;;\nesac\n', encoding='utf-8')
            askpass.chmod(0o700)
            store = oce_ref_store.RefStore(REMOTE, askpass=str(askpass))
            authorize = lambda grant: oce_intake.revalidate(grant, REPOSITORY)
            state = observe_merge(repo, store, run_id, pr, app_author_id=BOT_ID, authorize=authorize)
            if state['runs'][run_id].get('state') != 'complete':
                fetch_candidate(repo, state, run_id, api, str(askpass))
                oce_issue_reporter.publish(repo, store, run_id, api, app_author_id=BOT_ID, authenticated=True,
                                           authorize=authorize)
    except (KeyError, OSError, UnicodeError, ValueError, oce_ref_store.StoreError, oce_issue_reporter.ReporterError):
        print('Issue report could not be safely reconciled.', file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()
        os.environ.pop('GH_TOKEN', None)
    print('Issue report reconciled.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
