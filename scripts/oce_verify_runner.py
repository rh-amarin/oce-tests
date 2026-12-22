#!/usr/bin/env python3
"""Run a fresh agent turn through the trusted checkout and validate it.

This wrapper must be executed from a protected controller checkout. RUN_DIR is
runner-owned and must not be writable by the installer sandbox. Its helper
uses the pinned operator helpers when OCE_TRUSTED_HELPERS=yes. The OCE runtime
under test remains an external dependency, not an independently trusted proof.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_verifier

ROOT = Path(__file__).resolve().parents[1]
MAX_RESULT_BYTES = 2_000_000


def verify(run_dir, run=subprocess.run):
    root = Path(run_dir)
    try:
        namespace = (root / 'agent-namespace-id').read_text(encoding='utf-8').strip()
        agent = (root / 'agent-id').read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        raise oce_verifier.VerificationError('trusted agent identity is unavailable') from None
    if not namespace or not agent or len(namespace) > 256 or len(agent) > 256:
        raise oce_verifier.VerificationError('trusted agent identity is invalid')

    def submit_turn(namespace_id, agent_id, prompt):
        token = prompt.rsplit(' ', 1)[-1]
        env = os.environ.copy()
        env.update({'RUN_DIR': str(root), 'OCE_VERIFY_NAMESPACE': namespace_id,
                    'OCE_VERIFY_AGENT': agent_id, 'OCE_VERIFY_TOKEN': token})
        result_file = root / 'agent-result.json'
        try:
            result_file.unlink(missing_ok=True)
            result = run(['bash', str(ROOT / 'install-oce.sh'), 'chat'], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=720, check=False)
            if result.returncode or not result_file.is_file() or result_file.stat().st_size > MAX_RESULT_BYTES:
                raise oce_verifier.VerificationError('fresh agent turn failed')
            with result_file.open(encoding='utf-8') as stream:
                return json.load(stream)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise oce_verifier.VerificationError('fresh agent turn failed') from None

    return oce_verifier.verify_agent_turn(namespace, agent, submit_turn)


def main():
    try:
        run_dir = os.environ['RUN_DIR']
        result = verify(run_dir)
    except (KeyError, oce_verifier.VerificationError):
        print('Independent agent challenge failed.', file=sys.stderr)
        return 1
    # The private challenge and raw agent reply are never printed.
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
