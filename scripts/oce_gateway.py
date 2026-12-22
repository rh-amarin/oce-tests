#!/usr/bin/env python3
"""Fail-closed selection of the reusable Fullsend agent gateway.

A trusted HyperShell adapter must return normalized gateway records and provide
a single create operation. HyperShell gateway names are not unique. This module never deletes, updates or
rotates a gateway or provider. Ownership and placement must be read from the
service, not inferred from the name.
"""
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
