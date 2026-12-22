#!/usr/bin/env python3
"""Fail-closed selection of the reusable Fullsend agent gateway.

A trusted HyperShell adapter must return normalized gateway records and provide
a single create operation. HyperShell gateway names are not unique. This module never deletes, updates or
rotates a gateway or provider. Ownership and placement must be read from the
service, not inferred from the name.
"""
import oce_coordinator as journal

NAME = 'oce-tests'


class GatewayError(ValueError):
    pass


def _check(record, owner, placement, expected_id):
    if not isinstance(record, dict) or record.get('name') != NAME:
        raise GatewayError('unexpected gateway identity')
    gateway_id = record.get('id')
    if not isinstance(gateway_id, str) or not gateway_id.strip():
        raise GatewayError('gateway has no immutable id')
    if expected_id is not None and gateway_id != expected_id:
        raise GatewayError('gateway id changed')
    if record.get('owner') != owner or record.get('placement') != placement:
        raise GatewayError('gateway ownership or placement mismatch')
    if record.get('ready') is not True:
        raise GatewayError('gateway is not ready')
    return gateway_id


def ensure(client, owner, placement, expected_id=None, creation_reserved=False, global_visibility_verified=False):
    """Find or create exactly one gateway using a trusted service adapter.

    list_by_name must return a complete list or raise on any lookup failure.
    Since gateway names are not unique and list results are permission-filtered,
    the caller must independently verify global visibility before creation.
    The caller must durably reserve creation while holding exclusive ownership
    before passing creation_reserved=True. The adapter must return the created
    ID or raise if the result is unknown. A timeout must block further creation
    until independently reconciled; name uniqueness cannot be assumed.
    Readiness/endpoint verification must occur in the trusted adapter.
    """
    if not isinstance(owner, str) or not owner or not isinstance(placement, str) or not placement:
        raise GatewayError('expected owner and placement are required')
    if expected_id is not None and (not isinstance(expected_id, str) or not expected_id):
        raise GatewayError('invalid expected gateway id')
    try:
        matches = client.list_by_name(NAME)
    except Exception:
        raise GatewayError('gateway lookup failed') from None
    if not isinstance(matches, list) or len(matches) > 1:
        raise GatewayError('gateway lookup is incomplete or ambiguous')
    if matches:
        return {'id': _check(matches[0], owner, placement, expected_id), 'created': False}
    if expected_id is not None:
        raise GatewayError('known gateway disappeared')
    if global_visibility_verified is not True:
        raise GatewayError('global gateway visibility has not been verified')
    if creation_reserved is not True:
        raise GatewayError('gateway creation has not been durably reserved')
    try:
        created_id = client.create_once(NAME, owner, placement)
        matches = client.list_by_name(NAME)
    except Exception:
        raise GatewayError('gateway creation outcome requires reconciliation') from None
    if not isinstance(created_id, str) or not created_id or not isinstance(matches, list) or len(matches) != 1:
        raise GatewayError('gateway creation outcome requires reconciliation')
    return {'id': _check(matches[0], owner, placement, created_id), 'created': True}


class WorkerAgentGateway:
    """Select the reusable gateway while holding the durable run reservation.

    verify must independently authenticate the selected OpenShell endpoint.
    The caller may assert global visibility only using a trusted inventory.
    A client that can create must wait for readiness before returning from create.
    """
    def __init__(self, client, owner, placement, verify, global_visibility_verified=False):
        if not isinstance(owner, str) or not owner or not isinstance(placement, str) or not placement or not callable(verify):
            raise GatewayError('trusted gateway selection is required')
        self.client, self.owner, self.placement, self.verify = client, owner, placement, verify
        self.global_visibility_verified = global_visibility_verified is True

    def ensure(self, store, run_id, worker_id, generation):
        try:
            _, state = store.read()
            run = state['runs'][run_id]
            if (state.get('owner') != {'run_id': run_id, 'worker_id': worker_id, 'generation': generation} or
                    run.get('state') != 'preparing' or run.get('interrupt') is not None):
                raise ValueError
            known = state.get('gateway')
            if known is not None and (not isinstance(known, dict) or known.get('state') != 'ready'):
                raise ValueError
            expected = known.get('id') if known else None
            matches = self.client.list_by_name(NAME)
            if not isinstance(matches, list) or len(matches) > 1:
                raise ValueError
            if matches:
                selected = _check(matches[0], self.owner, self.placement, expected)
            else:
                if expected is not None or not self.global_visibility_verified:
                    raise ValueError
                journal.transact(store, journal.reserve_gateway_creation, run_id, worker_id, generation)
                selected = ensure(self.client, self.owner, self.placement, creation_reserved=True,
                                  global_visibility_verified=True)['id']
            if self.verify(selected) is not True:
                raise ValueError
            journal.transact(store, journal.record_gateway, run_id, worker_id, generation, selected)
            return selected
        except Exception:
            raise GatewayError('reusable gateway selection requires reconciliation') from None


class HsctlReadClient:
    """List visible gateways with hsctl; this adapter cannot create or mutate.

    An authenticated principal's list is permission-filtered. It is suitable
    for reconciling a previously recorded ID, not for proving global absence.
    Readiness here reflects service status; the caller must additionally log in
    and check the OpenShell endpoint before using the gateway.
    """
    def __init__(self, binary='hsctl'):
        self.binary = binary

    def list_by_name(self, name):
        import json
        import subprocess
        if name != NAME:
            raise GatewayError('unexpected gateway name')
        try:
            proc = subprocess.run([self.binary, 'list', 'gateways', '-o', 'json'],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=60, check=False)
            if proc.returncode or len(proc.stdout) > 10_000_000:
                raise GatewayError('gateway lookup failed')
            value = json.loads(proc.stdout)
            if (not isinstance(value, dict) or value.get('kind') != 'GatewayList' or
                    not isinstance(value.get('items'), list) or type(value.get('total')) is not int or
                    value['total'] != len(value['items'])):
                raise GatewayError('gateway listing is incomplete')
            result = []
            for item in value['items']:
                if not isinstance(item, dict) or not isinstance(item.get('name'), str):
                    raise GatewayError('gateway listing is invalid')
                if item['name'] != NAME:
                    continue
                if any(not isinstance(item.get(key), str) or not item[key] for key in ('id', 'created_by', 'cluster_id')):
                    raise GatewayError('gateway identity is incomplete')
                result.append({'name': NAME, 'id': item['id'], 'owner': item['created_by'],
                               'placement': item['cluster_id'],
                               'ready': item.get('phase') == 'Running' and item.get('status') == 'Healthy'})
            return result
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise GatewayError('gateway lookup failed') from None
