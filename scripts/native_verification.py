"""Trusted step 04 checks. Only fixed diagnostic codes may reach the repair sandbox."""
import json
from pathlib import Path
import sys

CONFIG_CODES = {
    'COMPUTE_DRIVER_MISMATCH', 'HARNESS_DESCRIPTOR_MISMATCH',
    'INVALID_GATEWAY_CONFIGURATION', 'PLUGIN_DRIVER_MISMATCH',
    'SANDBOX_HARNESS_UNSUPPORTED', 'RUNTIME_CODEX_PERMISSION_POLICY_INCOMPATIBLE',
}


def model_status(document):
    provider = document['drivers']['compute']['configuration']['runtime']['modelProvider']
    if not isinstance(provider, dict) or not isinstance(provider.get('baseUrl'), str):
        raise ValueError
    return ('ok' if provider.get('protocol') == 'openai-responses' and
            provider['baseUrl'] == 'https://api.enmaas.devshift.net/v1' else 'model-config')


def diagnosis(phase, diagnostics, run):
    if phase == 'verify-model-mismatch':
        return 'model-config'
    if phase == 'agent':
        for prefix in ('deployment', 'provision'):
            code = diagnostics.get(prefix + '_code')
            if diagnostics.get(prefix + '_status') == 'failed' and code in CONFIG_CODES:
                return code
        if diagnostics.get('phase') != 'verify_reply':
            return ''
    elif phase != 'verify-agent':
        return ''
    # An actual successful turn with the wrong text is different from a
    # timeout, failed provider call or missing result. Never forward the reply.
    outcome = json.loads((run / 'agent-result.json').read_text())['outcome']
    text = outcome['terminalReply']['text']
    if outcome['status'] == 'ok' and isinstance(text, str) and text:
        if phase == 'verify-agent':
            return 'challenge-mismatch'
        if 'OCE_READY' not in text:
            return 'readiness-mismatch'
    return ''


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'model':
            print(model_status(json.load(sys.stdin)))
        else:
            print(diagnosis(sys.argv[1], json.load(sys.stdin) or {}, Path(sys.argv[2])))
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        sys.exit(1)
