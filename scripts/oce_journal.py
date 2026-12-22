#!/usr/bin/env python3
"""Transactional primitives for an OCE workflow journal.

SQLite requires a durable, single-host filesystem with working SQLite locks.
This module is not a distributed lease or a GitHub Actions persistence backend.
"""
import json
import sqlite3

MAX_ATTEMPTS = 3
TRANSITIONS = {
    'queued': {'preparing', 'cancelled', 'revoked'},
    'preparing': {'testing', 'cleaning'},
    'testing': {'cleaning'},
    'cleaning': {'diagnosing', 'publishing', 'cleanup_blocked', 'cancelled', 'revoked', 'superseded'},
    'cleanup_blocked': {'cleaning'},
    'diagnosing': {'repairing', 'publishing', 'cancelled', 'revoked'},
    'repairing': {'preparing', 'publishing', 'cancelled', 'revoked'},
    'publishing': {'awaiting_merge', 'cancelled', 'revoked', 'superseded'},
    'awaiting_merge': {'finalizing', 'preparing', 'cancelled', 'revoked', 'superseded'},
    'finalizing': {'complete'},
    'cancelled': set(), 'revoked': set(), 'superseded': set(), 'complete': set(),
}


class JournalError(ValueError):
    pass


def connect(path):
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    db.execute('PRAGMA foreign_keys = ON')
    db.executescript('''
    CREATE TABLE IF NOT EXISTS runs (
      run_id TEXT PRIMARY KEY, repository_id INTEGER NOT NULL, issue_id INTEGER NOT NULL,
      grant_id INTEGER NOT NULL, request_sha256 TEXT NOT NULL, request_json TEXT NOT NULL,
      state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
      UNIQUE(repository_id, issue_id), UNIQUE(repository_id, grant_id));
    CREATE TABLE IF NOT EXISTS attempts (
      run_id TEXT NOT NULL REFERENCES runs(run_id), ordinal INTEGER NOT NULL,
      execution_id TEXT NOT NULL UNIQUE, candidate_sha TEXT NOT NULL,
      PRIMARY KEY(run_id, ordinal));
    ''')
    return db


def accept(db, run_id, grant):
    request = json.dumps(grant['request'], sort_keys=True, separators=(',', ':'))
    if not isinstance(run_id, str) or not run_id:
        raise JournalError('missing run id')
    try:
        db.execute('INSERT INTO runs (run_id, repository_id, issue_id, grant_id, request_sha256, request_json, state) '
                   'VALUES (?, ?, ?, ?, ?, ?, ?)',
                   (run_id, grant['repository_id'], grant['issue_id'], grant['grant_id'],
                    grant['request_sha256'], request, 'queued'))
    except sqlite3.IntegrityError as exc:
        raise JournalError('run, issue, or grant already recorded') from exc


def transition(db, run_id, expected, target):
    if target not in TRANSITIONS.get(expected, set()):
        raise JournalError('invalid state transition')
    # Only reserve_attempt may enter testing: state and reservation must commit together.
    if target == 'testing':
        raise JournalError('testing requires an atomic attempt reservation')
    result = db.execute('UPDATE runs SET state=? WHERE run_id=? AND state=?',
                        (target, run_id, expected))
    if result.rowcount != 1:
        raise JournalError('run missing or state changed')


def reserve_attempt(db, run_id, execution_id, candidate_sha):
    if not isinstance(execution_id, str) or not execution_id or not isinstance(candidate_sha, str) or not candidate_sha:
        raise JournalError('execution and candidate identities are required')
    db.execute('BEGIN IMMEDIATE')
    try:
        row = db.execute('SELECT state, attempts FROM runs WHERE run_id=?', (run_id,)).fetchone()
        if not row or row[0] != 'preparing':
            raise JournalError('run is not preparing')
        if row[1] >= MAX_ATTEMPTS:
            raise JournalError('attempt budget exhausted')
        ordinal = row[1] + 1
        db.execute('INSERT INTO attempts VALUES (?, ?, ?, ?)', (run_id, ordinal, execution_id, candidate_sha))
        db.execute('UPDATE runs SET attempts=?, state=? WHERE run_id=?', (ordinal, 'testing', run_id))
        db.execute('COMMIT')
        return ordinal
    except BaseException:
        db.execute('ROLLBACK')
        raise
