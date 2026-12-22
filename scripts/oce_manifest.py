#!/usr/bin/env python3
"""Validate and identify the immutable inputs of one compatibility run.

Only trusted resolver output belongs here. This module does not resolve tags,
verify signatures, or establish that a gateway actually has the stated build.
"""
import hashlib
import json
import re

SHA = re.compile(r'^[0-9a-f]{40,64}$')
DIGEST = re.compile(r'^\S+@sha256:[0-9a-f]{64}$')
HEX256 = re.compile(r'^[0-9a-f]{64}$')
SAFE_ID = re.compile(r'^[A-Za-z0-9._:+-]{1,200}$')
FIELDS = {'version', 'source_commit', 'oce_revision', 'controller_image', 'runtime_image',
          'envoy_image', 'postgres_image', 'sandbox_image', 'policy_sha256', 'scenario_sha256',
          'openshell_gateway_id', 'openshell_version', 'openshell_build'}


class ManifestError(ValueError):
    pass


def validate(value):
    if not isinstance(value, dict) or set(value) != FIELDS or type(value['version']) is not int or value['version'] != 1:
        raise ManifestError('invalid manifest fields or version')
    for key in ('source_commit', 'oce_revision'):
        if not isinstance(value[key], str) or not SHA.fullmatch(value[key]):
            raise ManifestError('invalid source revision')
    for key in ('controller_image', 'runtime_image', 'envoy_image', 'postgres_image', 'sandbox_image'):
        if not isinstance(value[key], str) or not DIGEST.fullmatch(value[key]):
            raise ManifestError('image is not digest pinned')
    for key in ('policy_sha256', 'scenario_sha256'):
        if not isinstance(value[key], str) or not HEX256.fullmatch(value[key]):
            raise ManifestError('invalid input digest')
    for key in ('openshell_gateway_id', 'openshell_version', 'openshell_build'):
        if not isinstance(value[key], str) or not SAFE_ID.fullmatch(value[key]):
            raise ManifestError('OpenShell identity is missing or invalid')
    return dict(value)


def identity(value):
    data = json.dumps(validate(value), sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    return hashlib.sha256(data).hexdigest()
