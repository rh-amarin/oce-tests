"""Public compatibility metadata. Never publish turn text, prompts or raw errors."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys


def counters(response):
    outcome = response.get('outcome') or {}
    reply = outcome.get('terminalReply') or {}
    usage = response.get('usage') or outcome.get('usage') or reply.get('usage') or {}
    result = {}
    for key, alias in [('input_tokens', 'inputTokens'), ('output_tokens', 'outputTokens'),
                       ('cost_usd', 'costUsd')]:
        value = usage.get(key, usage.get(alias))
        if type(value) is int or (key == 'cost_usd' and type(value) is float):
            if 0 <= value <= 10**10:
                result[key] = value
    return result


def read(path):
    return path.read_text().strip() if path.is_file() else ''


def usage(work, retries, native):
    turns = [counters({'usage': json.loads(line)}) for line in read(work/'usage.jsonl').splitlines()]
    if not native:
        for path in work.glob('fix/round-*/out/run.json'):
            try:
                price = str(json.loads(read(path) or '{}').get('cost', ''))
            except (ValueError, AttributeError):
                price = ''
            turns.append({'cost_usd': float(price[1:])} if re.fullmatch(r'\$\d{1,6}(?:\.\d+)?', price) else {})
    totals = {}
    for key in ('input_tokens', 'output_tokens', 'cost_usd'):
        values = [turn[key] for turn in turns if key in turn]
        totals[key] = sum(values) if values else None
    # Count both OCE checks and each repair. A failed stage can have missing usage.
    complete = len(turns) >= 2 + retries and all(len(turn) == 3 for turn in turns)
    totals['scope'] = 'complete' if complete else 'partial' if any(turns) else 'unavailable'
    return totals


def findings(work, retries):
    stages = {'render': 'Configuration rendering', 'postgres': 'Database setup',
              'install': 'Installation', 'worker': 'Worker setup', 'tenant': 'Tenant setup',
              'model': 'Model setup', 'bridge': 'Bridge setup', 'harness': 'Harness setup',
              'callback': 'Callback setup', 'console': 'Console setup'}
    diagnoses = {'model-config': 'Model provider configuration mismatch',
                 'challenge-mismatch': 'Unexpected challenge response',
                 'readiness-mismatch': 'Unexpected readiness response'}
    notes = {}
    for line in read(work/'rounds.tsv').splitlines():
        number, _, stage, _ = line.split('\t')
        notes[number] = stages.get(stage, 'Installer stage') + ' failed'
    for line in read(work/'verification.tsv').splitlines():
        number, code = line.split('\t')
        notes[number] = diagnoses.get(code, 'Agent configuration failed verification')
    return [f'Attempt {i} — {notes.get(str(i), "Installation failed")}. '
            f'Retested the updated installer on attempt {i+1}.' for i in range(1, retries+1)]


def metadata(work):
    state = json.loads(read(work/'state.json'))
    start, end = [read(work/name) for name in ('test-started', 'test-ended')]
    native = os.getenv('OCE_NATIVE') == 'true'
    retries = max(0, state['rounds']-1) if state.get('rounds') in (1, 2, 3) else None
    result_findings = findings(work, retries or 0)
    image_build = None
    images_text = read(work/'custom-images.json')
    if images_text:
        try:
            images = json.loads(images_text)
            valid_digest = r'quay[.]io/amarin/oce-tests@sha256:[0-9a-f]{64}'
            if (images.get('source') == 'custom' and re.fullmatch(r'[0-9a-f]{40}', images.get('revision', ''))
                    and all(re.fullmatch(valid_digest, images.get(key, '')) for key in ('controller', 'runtime'))):
                result_findings.append('Custom images were built on the test cluster and published to Quay.')
                image_build = 'custom'
        except (ValueError, AttributeError, TypeError):
            pass
    elif os.getenv('OCE_CUSTOM_BUILD') == 'no':
        try:
            oce = json.loads(read(work/'versions.json')).get('oce', {})
            if all(re.search(r'@sha256:[a-f0-9]{64}$', oce.get(key, '')) for key in ('controller', 'runtime')):
                image_build = 'prebuilt'
        except (ValueError, AttributeError, TypeError):
            pass
    if state.get('reason', '').endswith('(image manifest not found)'):
        result_findings.append('Image resolution failed: the requested image manifest was not found.')
    return dict(started_at=datetime.fromtimestamp(int(start), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ') if start else None,
                duration_seconds=int(end)-int(start) if start and end else None,
                workflow='native' if native else 'fullsend', retries=retries,
                findings=result_findings, image_build=image_build, usage=usage(work, retries or 0, native))


if __name__ == '__main__':
    if sys.argv[1] == 'turn':
        try:
            print(json.dumps(counters(json.loads(Path(sys.argv[2]).read_bytes()))))
        except (ValueError, AttributeError, OSError):
            print('{}')
    else:
        print(json.dumps(metadata(Path(sys.argv[1]))))
