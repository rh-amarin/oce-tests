#!/usr/bin/env python3
"""Optimistic, append-only Git-ref storage for a protected workflow journal.

The caller provisions a protected journal branch containing journal.json and
restricts all writers to the trusted controller. Never store credentials or
raw logs: Git history retains every committed value. This store supplies CAS,
not distributed fencing or authorization. A rejected/unknown push requires
reconciliation before retrying an external side effect.
"""
import json
import os
import re
import subprocess
import tempfile
from urllib.parse import urlsplit

REF = 'refs/heads/oce-workflow-journal'
MAX_BYTES = 1_000_000
SHA = re.compile(r'^[0-9a-f]{40,64}$')


class StoreError(RuntimeError):
    pass


class RefStore:
    def __init__(self, remote, askpass=None):
        if not isinstance(remote, str) or not remote or remote.startswith('-') or any(c in remote for c in '\n\r\x00'):
            raise StoreError('invalid journal remote')
        parsed = urlsplit(remote)
        if parsed.scheme and (parsed.scheme != 'https' or parsed.username or parsed.password):
            raise StoreError('journal remote must not contain credentials')
        if askpass is not None and (not isinstance(askpass, str) or not os.path.isabs(askpass)):
            raise StoreError('askpass must be an absolute trusted path')
        self.remote = remote
        self.askpass = askpass
        self.tmp = tempfile.TemporaryDirectory(prefix='oce-journal-')
        self.directory = self.tmp.name
        self._git('init', '--bare', '--quiet', self.directory, cwd=self.directory)

    def close(self):
        self.tmp.cleanup()

    def _git(self, *args, cwd=None, input_bytes=None):
        # Do not let inherited Git configuration, hooks, alternate repos or
        # replacement objects redefine what the trusted controller writes.
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0', 'GIT_AUTHOR_NAME': 'OCE journal',
                    'GIT_AUTHOR_EMAIL': 'oce-journal@invalid', 'GIT_COMMITTER_NAME': 'OCE journal',
                    'GIT_COMMITTER_EMAIL': 'oce-journal@invalid'})
        if self.askpass is not None:
            env['GIT_ASKPASS'] = self.askpass
        try:
            result = subprocess.run(['git', *args], cwd=cwd or self.directory, env=env,
                                    input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise StoreError('journal Git operation failed') from None
        if result.returncode:
            # Git stderr may contain credentials, remote URLs, or private details.
            raise StoreError('journal Git operation failed')
        return result.stdout

    def read(self):
        refs = self._git('ls-remote', '--refs', self.remote, REF).decode('ascii', 'strict').splitlines()
        if len(refs) != 1:
            raise StoreError('journal branch missing or ambiguous')
        fields = refs[0].split('\t')
        if len(fields) != 2 or fields[1] != REF or not SHA.fullmatch(fields[0]):
            raise StoreError('invalid journal ref')
        base = fields[0]
        self._git('fetch', '--quiet', '--no-tags', '--no-write-fetch-head', self.remote, base)
        size = int(self._git('cat-file', '-s', base + ':journal.json').strip())
        if size > MAX_BYTES:
            raise StoreError('journal exceeds size limit')
        raw = self._git('show', base + ':journal.json')
        try:
            state = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise StoreError('invalid journal JSON') from None
        if not isinstance(state, dict):
            raise StoreError('journal must be an object')
        return base, state

    def publish(self, parent, state):
        """Append one child of parent; return new SHA or fail on a stale parent."""
        if not isinstance(parent, str) or not SHA.fullmatch(parent) or not isinstance(state, dict):
            raise StoreError('invalid journal update')
        try:
            raw = (json.dumps(state, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
        except (TypeError, ValueError):
            raise StoreError('journal cannot be encoded') from None
        if len(raw) > MAX_BYTES:
            raise StoreError('journal exceeds size limit')
        # Construct a single-file tree so an update cannot smuggle unrelated files.
        blob = self._git('hash-object', '-w', '--stdin', input_bytes=raw).strip().decode('ascii')
        tree = self._git('mktree', input_bytes=f'100644 blob {blob}\tjournal.json\n'.encode()).strip().decode('ascii')
        commit = self._git('commit-tree', tree, '-p', parent, input_bytes=b'Update OCE workflow journal\n').strip().decode('ascii')
        if not SHA.fullmatch(commit):
            raise StoreError('invalid journal commit')
        # Require the exact observed ref, even if it was deleted. The only commit
        # built here is a direct child of parent; the lease cannot authorize a
        # history rewrite. The server must also deny force updates on this ref.
        self._git('push', '--quiet', '--force-with-lease=' + REF + ':' + parent,
                  self.remote, commit + ':' + REF)
        return commit
