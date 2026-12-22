#!/usr/bin/env python3
"""Per-attempt, gateway-scoped OCE credential lifecycle.

The caller authenticates the Git journal, gateway, expected endpoints and
runner environment. Credential creation is reserved before the external call;
unknown create/revoke outcomes retain the cluster lock for reconciliation.
"""
import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import subprocess
from urllib.parse import urlsplit

import oce_coordinator as journal


class CredentialError(ValueError):
    pass


class CredentialUncertain(CredentialError):
    pass


def _url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise CredentialError('invalid endpoint')
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or
                parsed.fragment or parsed.query or parsed.port is not None and not 1 <= parsed.port <= 65535):
            raise ValueError
    except ValueError:
        raise CredentialError('invalid endpoint') from None
    return value


def _private_destination(path):
    if not isinstance(path, str) or not os.path.isabs(path):
        raise CredentialError('credential output path is invalid')
    parent = Path(path).parent
    try:
        info = parent.stat()
        if (str(parent.resolve()) != str(parent) or not stat.S_ISDIR(info.st_mode) or
                info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077 or os.path.lexists(path)):
            raise ValueError
    except (OSError, ValueError):
        raise CredentialError('credential output directory is not private') from None


def create(store, run_id, worker_id, generation, execution_id, gateway_id, output_path,
           gateway_endpoint, token_endpoint, client, now=None):
    """Reserve then create one expiring user credential; never return its secret."""
    _private_destination(output_path)
    _url(gateway_endpoint)
    _url(token_endpoint)
    if not isinstance(execution_id, str) or not execution_id:
        raise CredentialError('invalid execution identity')
    name = 'oce-attempt-' + hashlib.sha256(execution_id.encode('utf-8')).hexdigest()[:24]
    # OCE manages its own workspace and providers, which requires admin on the
    # disposable runtime gateway. Never create this credential on the shared
    # Fullsend gateway or on an unrecorded gateway.
    try:
        _, state = store.read()
        run = state['runs'][run_id]
        target = run['test_gateway']
        if (state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation} or
                target.get('state') != 'ready' or target.get('id') != gateway_id or
                (state.get('gateway') or {}).get('id') == gateway_id):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise CredentialError('credential requires the recorded disposable gateway') from None
    journal.transact(store, journal.reserve_credential, run_id, worker_id, generation,
                     execution_id, gateway_id, name)
    try:
        client.create_once(gateway_id, name, output_path)
        info = os.lstat(output_path)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or
                info.st_uid != os.geteuid() or info.st_size > 100_000):
            raise ValueError
        with open(output_path, encoding='utf-8') as stream:
            data = json.load(stream)
        cred = data['credential']
        if (data['gateway_id'] != gateway_id or data['name'] != name or data['role'] != 'openshell-admin' or
                data['status'] != 'ready' or cred['grant_type'] != 'client_credentials' or
                cred['gateway_endpoint'] != gateway_endpoint or cred['token_endpoint'] != token_endpoint or
                not isinstance(cred['client_secret'], str) or not 1 <= len(cred['client_secret']) <= 8192 or
                not isinstance(cred['client_id'], str) or not cred['client_id'] or
                not isinstance(cred['audience'], str) or not cred['audience']):
            raise ValueError
        expiry = datetime.datetime.fromisoformat(data['expires_at'].replace('Z', '+00:00'))
        current = now or datetime.datetime.now(datetime.timezone.utc)
        if expiry.tzinfo is None or not datetime.timedelta(minutes=55) <= expiry - current <= datetime.timedelta(hours=2, minutes=5):
            raise ValueError
        account_id = data['id']
        subject = data['subject']
        if not isinstance(subject, str) or not re.fullmatch(
                r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', subject):
            raise ValueError
        journal.transact(store, journal.record_credential, run_id, worker_id, generation, execution_id, account_id, subject)
        return {'account_id': account_id, 'gateway_id': gateway_id, 'expires_at': data['expires_at'], 'path': output_path}
    except Exception:
        try:
            os.unlink(output_path)
        except OSError:
            pass
        raise CredentialUncertain('credential creation requires reconciliation') from None


def revoke(store, run_id, worker_id, generation, execution_id, client):
    """Revoke the recorded account and prove it is absent from a complete listing."""
    _, state = store.read()
    try:
        run = state['runs'][run_id]
        if (state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation} or
                run.get('state') not in ('testing', 'cleaning', 'cleanup_blocked')):
            raise ValueError
        attempt = run['attempts'][-1]
        if attempt['execution_id'] != execution_id:
            raise ValueError
        credential = attempt['credential']
        if credential['state'] != 'active':
            raise ValueError
        gateway, account = credential['gateway_id'], credential['account_id']
        # If delete times out it may have succeeded. Confirm absence; never
        # retry a create and never discard the reservation on uncertainty.
        try:
            client.delete(gateway, account)
        except Exception:
            pass
        accounts = client.list_accounts(gateway)
        if not isinstance(accounts, list) or any(not isinstance(x, dict) or not isinstance(x.get('id'), str) for x in accounts):
            raise ValueError
        if any(x['id'] == account for x in accounts):
            raise ValueError
        journal.transact(store, journal.clear_credential, run_id, worker_id, generation, execution_id, True)
    except Exception:
        raise CredentialUncertain('credential revocation requires reconciliation') from None
    return True


class HsctlClient:
    def __init__(self, binary='hsctl'):
        self.binary = binary

    def _run(self, *args, collect=False):
        try:
            proc = subprocess.run([self.binary, *args], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE if collect else subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=60, check=False)
            if proc.returncode or collect and len(proc.stdout) > 2_000_000:
                raise CredentialError('HyperShell request failed')
            return proc.stdout
        except (OSError, subprocess.TimeoutExpired):
            raise CredentialError('HyperShell request failed') from None

    def create_once(self, gateway, name, path):
        self._run('create', 'serviceAccount', '--gateway-id', gateway, '--name', name,
                  '--role', 'openshell-admin', '--expires-in', '2h', '--output-file', path)

    def delete(self, gateway, account):
        self._run('delete', 'serviceAccount', account, '--gateway-id', gateway, '--yes')

    def list_accounts(self, gateway):
        rows, totals = [], set()
        for page in range(1, 202):
            try:
                result = json.loads(self._run('list', 'serviceAccounts', '--gateway-id', gateway,
                                              '--page', str(page), '--size', '100', '-o', 'json', collect=True))
                batch, total = result['items'], result['total']
                if not isinstance(batch, list) or type(total) is not int or total < 0:
                    raise ValueError
                totals.add(total)
                rows.extend(batch)
                if len(batch) < 100:
                    break
            except (ValueError, KeyError, TypeError):
                raise CredentialError('invalid service-account listing') from None
        if len(totals) != 1 or next(iter(totals)) != len(rows) or len(rows) > 20_000:
            raise CredentialError('service-account listing is incomplete')
        return rows
