#!/usr/bin/env python3
"""Build a bounded agent failure summary without exporting provider messages."""
import json
import sys
from pathlib import Path

PHASES = ('preflight', 'operator_session', 'namespace', 'provision_request',
          'provision_status', 'deployment', 'turn', 'verify_reply', 'unknown')
PROVISION_PHASES = ('admitted', 'configuration', 'transport', 'handoff', 'unknown')
STATUSES = ('queued', 'pending', 'running', 'succeeded', 'failed', 'cancelled', 'unknown')
# Closed codes from OCE's provisioning and deployment contracts.
CODES = (
    'ACTIVE_REVISION_CHANGED',
    'ACTIVE_REVISION_RECOVERY',
    'ACTOR_REVOKED',
    'AGENT_GATEWAY_UNAUTHORIZED',
    'AGENT_GATEWAY_UNAVAILABLE',
    'AGENT_STOP_YIELDED',
    'AUTHORIZATION_DENIED',
    'BACKEND_UNAVAILABLE',
    'COMPUTE_DRIVER_MISMATCH',
    'CONVERGENCE_DEADLINE_EXCEEDED',
    'CREDENTIAL_ACTIVATION_PENDING',
    'CREDENTIAL_GATEWAY_MISMATCH',
    'CREDENTIAL_SOURCE_ENVIRONMENT_CONFLICT',
    'CREDENTIAL_SOURCE_UNAVAILABLE',
    'CREDENTIAL_WITHDRAWN',
    'DEPENDENCY_UNAVAILABLE',
    'DEVELOPMENT_MODE_REQUIRED',
    'EGRESS_PROVIDER_UNAVAILABLE',
    'EXECUTION_ADMISSION_UNAVAILABLE',
    'EXECUTION_ADMISSION_WITHDRAWAL_PENDING',
    'EXECUTION_ADMISSION_WITHDRAWN',
    'GATEWAY_CREDENTIAL_DELIVERY_REFUSED',
    'GITHUB_APP_CONFIGURATION_REQUIRED',
    'HARNESS_AUTH_REQUIRED',
    'HARNESS_AUTH_SOURCE_CHANGED',
    'HARNESS_AUTH_SOURCE_UNAVAILABLE',
    'HARNESS_CREDENTIAL_BOOTSTRAP_FAILED',
    'HARNESS_CREDENTIAL_BOOTSTRAP_PENDING',
    'HARNESS_CREDENTIAL_BOOTSTRAP_TIMEOUT',
    'HARNESS_DESCRIPTOR_MISMATCH',
    'INVALID_ACTIVE_REVISION',
    'INVALID_ADMITTED_REVISION',
    'INVALID_AGENT_PRINCIPAL',
    'INVALID_DRIVER_OBSERVATION',
    'INVALID_GATEWAY_CONFIGURATION',
    'INVALID_HARNESS_AUTH',
    'INVALID_REPOSITORY_ATTEMPT_OWNER',
    'INVALID_REPOSITORY_DRIVER_OBSERVATION',
    'INVALID_REVISION_OWNER',
    'INVALID_SECRET_BINDINGS',
    'INVALID_TARGET',
    'KUBERNETES_API_UNAVAILABLE',
    'KUBERNETES_SECRET_WRITE_FORBIDDEN',
    'LEASE_EXPIRED',
    'NAMESPACE_NOT_READY',
    'NAMESPACE_POD_QUOTA_EXCEEDED',
    'OAUTH_RECONNECT_REQUIRED',
    'PLUGIN_DRIVER_MISMATCH',
    'PREDECESSOR_STOP_RECOVERY',
    'PREDECESSOR_STOP_YIELDED',
    'PROVISIONING_CANCELLED',
    'PROVISIONING_DEPENDENCY_UNAVAILABLE',
    'PROVISIONING_DEPLOYMENT_FAILED',
    'PROVISIONING_DEPLOYMENT_PENDING',
    'PROVISIONING_FAILED',
    'PROVISIONING_OUTCOME_UNKNOWN',
    'PROVISIONING_REJECTED',
    'PROVISIONING_WORK_NOT_FOUND',
    'REFUSED_CANDIDATE_STOP_PENDING',
    'REPOSITORY_BINDING_CHANGED',
    'REPOSITORY_BINDING_UNAVAILABLE',
    'REPOSITORY_CREDENTIAL_DEADLINE_EXCEEDED',
    'REPOSITORY_DRIVER_MISMATCH',
    'REPOSITORY_EXECUTION_CHANGED',
    'REPOSITORY_EXECUTION_CLOSED',
    'REPOSITORY_EXECUTION_REDEPLOY_REQUIRED',
    'REPOSITORY_EXECUTION_REPLACED',
    'REPOSITORY_EXECUTION_UNVERIFIED',
    'REPOSITORY_GIT_MATERIAL_PENDING',
    'REPOSITORY_GIT_PROFILE_UNSUPPORTED',
    'REPOSITORY_GIT_ROUTE_BLOCKED',
    'REPOSITORY_GIT_ROUTE_PENDING',
    'REPOSITORY_GIT_SENDER_UNQUALIFIED',
    'REPOSITORY_GIT_TOKEN_PENDING',
    'REPOSITORY_GIT_TOKEN_QUARANTINED',
    'REPOSITORY_POLICY_PLACEMENT_UNSUPPORTED',
    'REPOSITORY_PREPARED_ADMISSION_UNAVAILABLE',
    'REPOSITORY_PROXY_ADMISSION_MISMATCH',
    'REPOSITORY_REVISION_STOPPED',
    'REPOSITORY_REVISION_SUPERSEDED',
    'REPOSITORY_RUNTIME_UNSUPPORTED',
    'REPOSITORY_SESSION_NO_LONGER_CURRENT',
    'REPOSITORY_SESSION_RECOVERY_UNSAFE',
    'REPOSITORY_STANDING_APPROVAL_REMOVED',
    'REPOSITORY_STANDING_POLICY_CHANGED',
    'REVISION_IMAGE_PULL_FAILED',
    'REVISION_INCOMPLETE',
    'REVISION_SNAPSHOT_CONFLICT',
    'REVISION_STOPPED',
    'REVISION_SUPERSEDED',
    'REVISION_UNSCHEDULABLE',
    'RUNTIME_AUTHENTICATION_FAILED',
    'RUNTIME_CODEX_PERMISSION_POLICY_INCOMPATIBLE',
    'RUNTIME_CODEX_REQUIREMENTS_TOO_LARGE',
    'RUNTIME_CPU_STARVED',
    'RUNTIME_LOGIN_FAILED',
    'RUNTIME_MODEL_PROBE_FAILED',
    'RUNTIME_MODEL_PROBE_TIMEOUT',
    'RUNTIME_STARTUP_FAILED',
    'RUNTIME_STATE_LOCK_UNVERIFIED',
    'SANDBOX_ADMISSION_LIMIT_REACHED',
    'SANDBOX_GATEWAY_UNAUTHORIZED',
    'SANDBOX_GATEWAY_UNAVAILABLE',
    'SANDBOX_HARNESS_UNSUPPORTED',
    'SANDBOX_POD_LABELS_NOT_PERMITTED',
    'SANDBOX_POLICY_REJECTED',
    'SANDBOX_RECREATION_REQUIRED',
    'SANDBOX_REPOSITORY_RECIPIENT_UNVERIFIED',
    'SANDBOX_SECRET_ENVIRONMENT_UNSUPPORTED',
    'SANDBOX_WORKLOAD_IMMUTABLE',
    'SECRET_BINDING_UNAVAILABLE',
    'SECRET_DRIVER_MISMATCH',
    'SERVICE_ACCOUNT_BACKEND_MISMATCH',
    'SUPERSEDED_STOP_YIELDED',
    'UNKNOWN_FAILURE',
    'WORKSPACE_NODE_BINDING_PENDING',
    'WORKSPACE_NODE_PENDING',
    'WORKSPACE_NODE_RECONNECT_PENDING',
    'WORKSPACE_SETUP_REFUSED',
    'WORKSPACE_SETUP_RETRYING',
    'WORKSPACE_SETUP_UNSUPPORTED',
    'unknown',
)
KINDS = ('PROBE_STATUS', 'PROCESS_EXIT', 'INVALID_OUTPUT', 'WRAPPER_ERROR', 'unknown')
PROBE_DETAILS = ('format', 'rate_limit', 'billing', 'model_not_found', 'no_model', 'other',
                 'turn-failed', 'error-event', 'tool-event', 'unexpected-event', 'no-reply', 'unknown')
INVALID_OUTPUT_DETAILS = ('json', 'shape')
PROCESS_EXIT_DETAILS = ('exit-1', 'exit-2', 'exit-126', 'exit-127', 'exit-137', 'exit-143',
                        'signal-SIGKILL', 'signal-SIGTERM', 'error-ENOENT', 'error-EACCES',
                        'error-ENOBUFS', 'error-ECONNREFUSED', 'error-ETIMEDOUT')
DETAILS = PROBE_DETAILS + INVALID_OUTPUT_DETAILS + PROCESS_EXIT_DETAILS
RETRIED = ('yes', 'no', 'unknown')
MODES = ('request', 'request-seeded', 'turn', 'audit', 'unknown')
HELPER_REASONS = ('source_pod', 'source_metadata', 'job_create', 'job_uid',
                  'input_create', 'policy_create', 'job_poll', 'job_failed',
                  'job_timeout', 'job_logs', 'cleanup', 'unknown')
TURN_STATUSES = ('ok', 'error', 'unknown')
TERMINATIONS = ('Completed', 'Error', 'OOMKilled', 'DeadlineExceeded', 'ContainerCannotRun', 'unknown')
FIELDS = {'phase': PHASES, 'provision_status': STATUSES, 'provision_phase': PROVISION_PHASES, 'provision_code': CODES,
          'last_attempt_code': CODES, 'deployment_status': STATUSES,
          'deployment_code': CODES, 'probe_kind': KINDS, 'probe_detail': DETAILS, 'probe_retried': RETRIED,
          'turn_status': TURN_STATUSES, 'helper_mode': MODES, 'helper_reason': HELPER_REASONS,
          'helper_termination': TERMINATIONS}
INT_FIELDS = {'helper_exit_code': (-1, 255)}
MAX_BYTES = 1024 * 1024


def member(value, allowed):
    return value if isinstance(value, str) and value in allowed else 'unknown'


def nested(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def read_json(path):
    try:
        with path.open('rb') as f:
            raw = f.read(MAX_BYTES + 1)
        return json.loads(raw) if len(raw) <= MAX_BYTES else {}
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}


def read_phase(path):
    try:
        with path.open('rb') as f:
            return f.read(128).decode('utf-8').strip()
    except (OSError, UnicodeError):
        return ''


def sanitize(value):
    if not isinstance(value, dict):
        value = {}
    result = {name: member(value.get(name), allowed) for name, allowed in FIELDS.items()}
    for name, (minimum, maximum) in INT_FIELDS.items():
        number = value.get(name)
        result[name] = number if type(number) is int and minimum <= number <= maximum else -1
    return result


def from_run(root):
    provision = read_json(root / 'agent-provision-status.json')
    deployment = read_json(root / 'failed-deployment.json')
    turn = read_json(root / 'agent-result.json')
    helper = read_json(root / 'agent-helper-failure.json')
    detail = nested(deployment, 'data', 'error', 'data', 'runtimeFailure', 'cause', 'detail')
    kind = nested(deployment, 'data', 'error', 'data', 'runtimeFailure', 'cause', 'kind')
    if not isinstance(kind, str):
        kind = None
    retried = 'unknown'
    if isinstance(detail, str) and detail:
        was_retried = detail.endswith('-attempt2')
        token = detail[:-len('-attempt2')] if was_retried else detail
        allowed = {'PROBE_STATUS': PROBE_DETAILS, 'INVALID_OUTPUT': INVALID_OUTPUT_DETAILS,
                   'PROCESS_EXIT': PROCESS_EXIT_DETAILS}.get(kind, ())
        if token in allowed:
            detail, retried = token, 'yes' if was_retried else 'no'
        else:
            detail = 'unknown'
    return sanitize({
        'phase': read_phase(root / 'agent-diagnostic-phase'),
        'provision_status': nested(provision, 'data', 'status'),
        'provision_phase': nested(provision, 'data', 'phase'),
        'provision_code': nested(provision, 'data', 'error', 'code'),
        'last_attempt_code': nested(provision, 'data', 'progress', 'lastAttempt', 'code'),
        'deployment_status': nested(deployment, 'data', 'status'),
        'deployment_code': nested(deployment, 'data', 'error', 'code'),
        'probe_kind': kind,
        'probe_detail': detail,
        'probe_retried': retried,
        'turn_status': nested(turn, 'outcome', 'status') or nested(helper, 'turn_status'),
        'helper_mode': nested(helper, 'mode'),
        'helper_reason': nested(helper, 'reason'),
        'helper_termination': nested(helper, 'termination'),
        'helper_exit_code': nested(helper, 'exit_code'),
    })


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ('from-run', 'sanitize-result'):
        raise SystemExit('usage: agent-diagnostics.py from-run DIR | sanitize-result FILE')
    if sys.argv[1] == 'from-run':
        result = from_run(Path(sys.argv[2]))
    else:
        result = sanitize(nested(read_json(Path(sys.argv[2])), 'agent_diagnostics'))
    print(json.dumps(result, separators=(',', ':'), sort_keys=True))


if __name__ == '__main__':
    main()
