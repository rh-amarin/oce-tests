#!/usr/bin/env python3
"""Exercise the safe diagnostic boundary with realistic and hostile fixtures."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/agent-diagnostics.py'
spec = importlib.util.spec_from_file_location('agent_diagnostics', SCRIPT)
diagnostics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostics)
CANARY = 'TOP_SECRET_CANARY_do_not_publish'


def run(*args):
    p = subprocess.run([sys.executable, '-I', str(SCRIPT), *map(str, args)],
                       check=True, text=True, capture_output=True)
    assert CANARY not in p.stdout and CANARY not in p.stderr
    return json.loads(p.stdout)


def write(path, value):
    path.write_text(json.dumps(value))


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / 'agent-diagnostic-phase').write_text('deployment\n')
    write(root / 'agent-provision-status.json', {'data': {
        'status': 'failed', 'phase': 'handoff',
        'error': {'code': 'PROVISIONING_DEPLOYMENT_FAILED', 'message': CANARY},
        'progress': {'lastAttempt': {'code': 'DEPENDENCY_UNAVAILABLE', 'message': CANARY}},
    }, 'credential': CANARY})
    write(root / 'failed-deployment.json', {'data': {
        'status': 'failed', 'error': {'code': 'RUNTIME_MODEL_PROBE_FAILED', 'message': CANARY,
        'data': {'runtimeFailure': {'cause': {'kind': 'PROBE_STATUS', 'detail': 'model_not_found-attempt2', 'message': CANARY}}}},
    }})
    write(root / 'agent-helper-failure.json', {'mode': 'turn', 'reason': 'job_failed',
        'termination': 'OOMKilled', 'exit_code': 137, 'turn_status': 'error', 'message': CANARY})
    got = run('from-run', root)
    assert got == {'phase': 'deployment', 'provision_status': 'failed', 'provision_phase': 'handoff',
        'provision_code': 'PROVISIONING_DEPLOYMENT_FAILED', 'last_attempt_code': 'DEPENDENCY_UNAVAILABLE',
        'deployment_status': 'failed', 'deployment_code': 'RUNTIME_MODEL_PROBE_FAILED',
        'probe_kind': 'PROBE_STATUS', 'probe_detail': 'model_not_found', 'probe_retried': 'yes', 'turn_status': 'error',
        'helper_mode': 'turn', 'helper_reason': 'job_failed', 'helper_termination': 'OOMKilled', 'helper_exit_code': 137}

    # Untrusted values are never forwarded, even if they look like fields we use.
    poisoned = {key: CANARY for key in diagnostics.FIELDS}
    poisoned['helper_exit_code'] = True
    poisoned['extra'] = CANARY
    result_path = root / 'result.json'
    write(result_path, {'agent_diagnostics': poisoned})
    safe = run('sanitize-result', result_path)
    assert all(value == 'unknown' for key, value in safe.items() if key != 'helper_exit_code')
    assert safe['helper_exit_code'] == -1 and 'extra' not in safe
    (root / 'agent-provision-status.json').write_text('{malformed ' + CANARY)
    (root / 'failed-deployment.json').write_bytes(b'x' * (diagnostics.MAX_BYTES + 1))
    (root / 'agent-diagnostic-phase').write_text(CANARY)
    (root / 'agent-helper-failure.json').unlink()
    damaged = run('from-run', root)
    assert damaged['phase'] == damaged['provision_code'] == damaged['deployment_code'] == 'unknown'
    assert damaged['helper_exit_code'] == -1
    write(root / 'failed-deployment.json', {'data': {'error': {'data': {'runtimeFailure': {'cause': {'kind': [], 'detail': CANARY}}}}}})
    assert run('from-run', root)['probe_kind'] == 'unknown'

    # A validated result survives the post-script and the report re-sanitizes it.
    iteration = root / 'iteration'
    iteration.mkdir()
    output = root / 'out.json'
    result = {'result': 'FAIL', 'exit_code': 1, 'failed_step': 'agent', 'seconds': 17,
              'agent_diagnostics': got}
    write(iteration / 'agent-result.json', result)
    schema = json.loads((ROOT / '.fullsend/schemas/oce-install-result.schema.json').read_text())
    diagnostic_schema = schema['properties']['agent_diagnostics']
    assert diagnostic_schema['additionalProperties'] is False
    assert set(diagnostic_schema['required']) == set(diagnostics.FIELDS) | set(diagnostics.INT_FIELDS)
    for key, values in diagnostics.FIELDS.items():
        definition = diagnostic_schema['properties'][key]
        if '$ref' in definition:
            assert definition['$ref'] == '#/$defs/agentDiagnosticCode'
            definition = schema['$defs']['agentDiagnosticCode']
        assert definition['enum'] == list(values)
    for key, bounds in diagnostics.INT_FIELDS.items():
        assert diagnostic_schema['properties'][key] == {'type': 'integer', 'minimum': bounds[0], 'maximum': bounds[1]}
    try:
        import jsonschema
    except ImportError:
        jsonschema = None
    if jsonschema:
        jsonschema.validate(result, schema)
        for forged in (dict(result, agent_diagnostics=dict(got, phase=CANARY)),
                       dict(result, failed_step=CANARY), dict(result, result='PASS')):
            try:
                jsonschema.validate(forged, schema)
                raise AssertionError('schema accepted an unsafe result')
            except jsonschema.ValidationError:
                pass
    env = dict(os.environ, OCE_INSTALL_OUTPUT=str(output), FULLSEND_VALIDATED_ITERATION_DIR=str(iteration))
    subprocess.run(['bash', str(ROOT / '.fullsend/scripts/post-oce-install.sh')], env=env, check=True, capture_output=True)
    assert json.loads(output.read_text()) == result
    state = {'result': 'FAIL', 'reason': 'failed', 'rounds': 1, 'max_rounds': 1,
             'seconds': 17, 'deadline_seconds': 60, 'prefix': 'fs1', 'failed_step': 'agent',
             'agent_diagnostics': dict(got, provision_code=CANARY)}
    write(root / 'state.json', state)
    report = subprocess.run(['bash', str(ROOT / 'scripts/render-report.sh'), str(root)],
                            text=True, capture_output=True, check=True)
    assert CANARY not in report.stdout + report.stderr
    assert 'Agent failure diagnostics' in report.stdout and 'OOMKilled' in report.stdout
    assert '`unknown`' in report.stdout
print('agent diagnostics: safe extraction, schema, post-script, and report passed')
