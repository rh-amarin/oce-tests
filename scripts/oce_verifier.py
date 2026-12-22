#!/usr/bin/env python3
"""Independent challenge verification for a trusted OCE test controller.

The controller must supply a trusted transport that submits a fresh turn to the
specified agent and retrieves that same run's result directly from OCE. Never
supply a callback that reads sandbox-provided files or runs candidate code.
"""
import hashlib
import secrets

MAX_REPLY_CHARS = 100_000


class VerificationError(ValueError):
    """The independent turn could not establish a successful agent task."""


def verify_agent_turn(namespace_id, agent_id, submit_turn):
    """Submit a fresh challenge and return bounded, non-secret evidence.

    submit_turn(namespace_id, agent_id, prompt) must perform a real OCE call,
    wait for the corresponding run, and return a dictionary with runId and
    outcome. Exceptions and reply contents are deliberately not exposed.
    """
    if not isinstance(namespace_id, str) or not namespace_id.strip():
        raise VerificationError('missing namespace identity')
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise VerificationError('missing agent identity')
    nonce = secrets.token_hex(24)
    challenge = 'OCE_READY_' + nonce
    prompt = 'Reply with exactly this token: ' + challenge
    try:
        response = submit_turn(namespace_id, agent_id, prompt)
    except Exception:
        raise VerificationError('agent turn transport failed') from None
    if not isinstance(response, dict):
        raise VerificationError('invalid agent turn response')
    run_id = response.get('runId')
    outcome = response.get('outcome')
    if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 256 or not isinstance(outcome, dict):
        raise VerificationError('invalid agent turn identity')
    if outcome.get('runId', run_id) != run_id or outcome.get('status') != 'ok':
        raise VerificationError('agent turn did not complete successfully')
    reply = outcome.get('terminalReply')
    text = reply.get('text') if isinstance(reply, dict) else None
    if not isinstance(text, str) or len(text) > MAX_REPLY_CHARS or challenge not in text:
        raise VerificationError('agent did not answer the fresh challenge')
    return {
        'namespace_id': namespace_id,
        'agent_id': agent_id,
        'run_id': run_id,
        'challenge_sha256': hashlib.sha256(challenge.encode('ascii')).hexdigest(),
        'result': 'pass',
    }
