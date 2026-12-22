#!/usr/bin/env python3
"""Persist a guarded repair commit before its test attempt.

The caller authenticates the journal, Git objects, issue grant and askpass
helper. A new per-attempt ref uses an absence lease and is read back before
its journal reservation becomes ready. An uncertain outcome is not retried.
"""
import os
import subprocess

import oce_candidate
import oce_coordinator as journal
import oce_manifest
import redact

REMOTE = 'https://github.com/rh-amarin/oce-tests.git'


class CandidateRefError(ValueError):
    pass


def _remote(repo, env, args, *, collect, timeout):
    return subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', repo, *args], env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if collect else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=timeout, check=False)


class CandidateRefs:
    def __init__(self, askpass, authorize):
        if not isinstance(askpass, str) or not os.path.isabs(askpass) or not callable(authorize):
            raise CandidateRefError('protected candidate authority is required')
        self.askpass, self.authorize = askpass, authorize

    def _environment(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': self.askpass})
        return env

    @staticmethod
    def _read_ref(repo, env, ref):
        try:
            result = _remote(repo, env, ['ls-remote', '--refs', REMOTE, ref], collect=True, timeout=60)
            if result.returncode or len(result.stdout) > 1000:
                raise ValueError
            rows = result.stdout.decode('ascii').splitlines()
            if not rows:
                return None
            if len(rows) != 1:
                raise ValueError
            fields = rows[0].split('\t')
            if len(fields) != 2 or fields[1] != ref or not oce_manifest.SHA.fullmatch(fields[0]):
                raise ValueError
            return fields[0]
        except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
            raise CandidateRefError('candidate ref could not be read') from None

    def persist(self, store, run_id, worker_id, generation, repo, sha, manifest):
        try:
            if not isinstance(repo, str) or not os.path.isabs(repo):
                raise ValueError
            _, state = store.read()
            run = state['runs'][run_id]
            if (state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation} or
                    run.get('state') != 'preparing' or run.get('interrupt') is not None or
                    run['manifest']['sha256'] != oce_manifest.identity(manifest) or
                    self.authorize(run['grant']) is not True):
                raise ValueError
            base = manifest['source_commit']
            oce_candidate.validate_candidate(repo, base, sha)
            patch = oce_candidate._git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                                       '--unified=0', base, sha, '--', 'install-oce.sh').stdout
            if len(patch) > 120_000:
                raise ValueError
            added = '\n'.join(line[1:] for line in patch.decode('utf-8').splitlines()
                              if line.startswith('+') and not line.startswith('+++'))
            if any(regex.sub(replacement, added) != added for regex, replacement in redact.PATTERNS + redact.WEAK):
                raise ValueError
            _, state = journal.transact(store, journal.reserve_candidate, run_id, worker_id, generation, sha)
            ordinal = len(state['runs'][run_id]['attempts']) + 1
            record = state['runs'][run_id]['candidates'][str(ordinal)]
            ref, env = 'refs/heads/' + record['branch'], self._environment()
            try:
                _remote(repo, env, ['push', '--quiet', '--force-with-lease=' + ref + ':',
                                                REMOTE, sha + ':' + ref], collect=False, timeout=120)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if self._read_ref(repo, env, ref) != sha:
                raise ValueError
            journal.transact(store, journal.record_candidate, run_id, worker_id, generation, ordinal, record['branch'], sha)
            return True
        except (KeyError, AttributeError, OSError, UnicodeError, TypeError, ValueError,
                oce_candidate.CandidateError, oce_manifest.ManifestError, journal.CoordinationError):
            raise CandidateRefError('candidate publication requires reconciliation') from None

    def reconcile(self, store, run_id, worker_id, generation, repo, ordinal):
        """Read an uncertain ref once; never create or overwrite it here."""
        try:
            _, state = store.read()
            run = state['runs'][run_id]
            if state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation}:
                raise ValueError
            record = run['candidates'][str(ordinal)]
            if record['state'] != 'creating':
                raise ValueError
            ref = 'refs/heads/' + record['branch']
            head = self._read_ref(repo, self._environment(), ref)
            if run.get('interrupt') is not None:
                journal.transact(store, journal.abandon_candidate, run_id, worker_id, generation, ordinal, head)
                return False
            if head != record['candidate_sha'] or self.authorize(run['grant']) is not True:
                raise ValueError
            journal.transact(store, journal.record_candidate, run_id, worker_id, generation,
                             ordinal, record['branch'], record['candidate_sha'])
            return True
        except (KeyError, AttributeError, OSError, TypeError, ValueError, journal.CoordinationError):
            raise CandidateRefError('candidate publication requires reconciliation') from None
