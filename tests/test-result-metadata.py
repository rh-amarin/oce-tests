"""Public result fields use fixed labels and numeric counters only."""
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from result_metadata import counters, metadata

with tempfile.TemporaryDirectory() as d:
    w = Path(d)
    os.environ['OCE_NATIVE'] = 'true'
    (w/'state.json').write_text('{"rounds":1}')
    result = metadata(w)
    assert result['retries'] == 0 and result['findings'] == []
    assert result['image_build'] is None
    assert result['usage']['scope'] == 'unavailable' and result['usage']['cost_usd'] is None
    (w/'test-started').write_text('1767225600')
    (w/'test-ended').write_text('1767225666')
    (w/'state.json').write_text('{"rounds":3}')
    (w/'rounds.tsv').write_text('1\t1\trender\t5\n2\t1\tprivate\t9\n')
    (w/'verification.tsv').write_text('2\tmodel-config\n')
    sample = counters({'outcome': {'terminalReply': {'text': 'private', 'usage':
                       {'inputTokens': 5, 'outputTokens': 3, 'costUsd': 0.02, 'other': 'private'}}}})
    assert counters({'usage': {'input_tokens': True, 'cost_usd': 'private', 'output_tokens': -1}}) == {}
    (w/'usage.jsonl').write_text((json.dumps(sample)+'\n')*4)
    result = metadata(w)
    assert result['started_at'] == '2026-01-01T00:00:00Z' and result['duration_seconds'] == 66
    assert result['retries'] == 2 and 'rendering' in result['findings'][0]
    assert 'Model provider' in result['findings'][1] and 'private' not in json.dumps(result)
    assert result['usage'] == dict(input_tokens=20, output_tokens=12, cost_usd=0.08, scope='complete')
    (w/'usage.jsonl').write_text('{}\n{"input_tokens":11}\n')
    assert metadata(w)['usage']['scope'] == 'partial'
    os.environ['OCE_CUSTOM_BUILD'] = 'yes'
    image = 'quay.io/amarin/oce-tests@sha256:' + 'a'*64
    (w/'custom-images.json').write_text(json.dumps({'source':'custom', 'revision':'b'*40,
                                                   'controller':image, 'runtime':image}))
    assert metadata(w)['image_build'] == 'custom'
    (w/'custom-images.json').write_text('{"source":"custom","controller":"invalid"}')
    assert metadata(w)['image_build'] is None
    (w/'custom-images.json').unlink()
    os.environ['OCE_CUSTOM_BUILD'] = 'no'
    (w/'versions.json').write_text(json.dumps({'oce':{'controller':image, 'runtime':image}}))
    assert metadata(w)['image_build'] == 'prebuilt'
    (w/'versions.json').write_text('{"oce":{"controller":"invalid"}}')
    assert metadata(w)['image_build'] is None
    os.environ['OCE_NATIVE'] = 'false'
    (w/'fix/round-1/out').mkdir(parents=True)
    (w/'fix/round-1/out/run.json').write_text('{"cost":"$0.40"}')
    assert metadata(w)['usage']['cost_usd'] == 0.4
print('Public test metadata passed.')
