"""OpenShell agent. Only two tools: request installation or one literal edit and retest."""
import difflib
import http.client
import json
from pathlib import Path
import re
import sys


def infer(host, token, prompt):
    if not re.fullmatch(r'oce-relay-[a-f0-9]{16}\.[a-z0-9.-]+', host):
        raise ValueError
    conn = http.client.HTTPSConnection(host, timeout=140)
    conn.request('POST', '/v1/responses', json.dumps({'model': 'gpt-6-luna', 'input': prompt}),
                 {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    response = conn.getresponse()
    if response.status != 200:
        raise ValueError
    parts = [part['text'] for item in json.load(response)['output'] if item['type'] == 'message'
             for part in item['content'] if part['type'] == 'output_text']
    return json.loads(''.join(parts))


def alternatives(source, failure):
    """Match a failed stage's lookups against local declarations. Keep names local."""
    match = re.search(r'failed at the ([a-z-]+) stage', failure)
    if not match:
        return []
    stage = re.search(r'^stage_' + match[1].replace('-', '_') + r'\(\) \{.*?^\}', source, re.M | re.S)
    if not stage:
        return []
    edits = []
    for kind, declaration, lookup in (
        ('service', r'kind: Service\s+metadata: \{name: ([a-z0-9-]+)\}', r'get (?:svc|service) ([a-z0-9-]+)\b'),
        ('variable', r'\b([A-Z][A-Z_0-9]{3,})=', r'\$\{?([A-Z][A-Z_0-9]{3,})\b'),
    ):
        known = sorted(set(re.findall(declaration, source)))
        for ref in re.finditer(lookup, stage.group()):
            name = ref[1]
            if name in known or source.count(ref.group()) != 1:
                continue
            for target in difflib.get_close_matches(name, known, n=3, cutoff=0.82):
                score = round(difflib.SequenceMatcher(None, name, target).ratio(), 3)
                facts = dict(kind=kind, similarity=score, declarations=source.count(target))
                edits.append((facts, ref.group(), ref.group().replace(name, target)))
    return edits[:12]


def decide(source, failure, ask):
    if not failure:
        task = ('Run the OCE compatibility test. Request the fixed isolated installer tool '
                'followed by independent OCE agent creation and challenge. '
                'Return only {"action":"install"}. No shell commands.')
        return {'action': 'install'} if ask(task) == {'action': 'install'} else {'action': 'stop'}
    edits = alternatives(source, failure)
    # Only the fixed diagnostic category and abstract facts leave the sandbox.
    category = 'missing-resource' if 'category: missing-resource.' in failure else 'template'
    task = ('Investigate an OCE installer ' + category + ' error. Each zero-based option '
            'replaces a unique undeclared reference in the failing stage with a declared '
            'name of the same kind. Similarity is 0 to 1, declarations counts target uses. '
            'For a clear typo select the smallest plausible fix and request retest with '
            '{"action":"repair","index":0} using the chosen index. For ambiguity, '
            'infrastructure or no match return {"action":"stop"}. Only JSON. Options: '
            + json.dumps([facts for facts, _, _ in edits]))
    decision = ask(task)
    index = decision.get('index')
    if decision.get('action') == 'repair' and type(index) is int and 0 <= index < len(edits):
        return {'action': 'repair', 'index': index}
    return {'action': 'stop'}


def patch(directory, decision):
    source = (directory / 'input/repo/install-oce.sh').read_text()
    failure = (directory / 'input/log.txt').read_text()
    edits = alternatives(source, failure)
    index = decision.get('index')
    if decision.get('action') != 'repair' or type(index) is not int or not 0 <= index < len(edits):
        return
    _, old, new = edits[index]
    updated = source.replace(old, new)
    diff = difflib.unified_diff(source.splitlines(True), updated.splitlines(True),
                                'a/install-oce.sh', 'b/install-oce.sh')
    (directory / 'out/patch.diff').write_text(''.join(diff))
    (directory / 'out/result.json').write_text('{"cause":"script","fresh":false}')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'patch':
        patch(Path(sys.argv[2]), json.load(sys.stdin))
    else:
        host = Path('host').read_text().strip()
        token = Path('token').read_text().strip()
        print(json.dumps(decide(Path('source').read_text(), Path('failure').read_text(),
                                lambda task: infer(host, token, task))))
