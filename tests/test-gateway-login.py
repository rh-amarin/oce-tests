#!/usr/bin/env python3
"""Concurrent gateway renewals must not collide on their temporary files."""
import concurrent.futures
import importlib.util
import json
from pathlib import Path
import stat
import tempfile

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gateway_login', root / 'scripts/hosted/gateway_login.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

with tempfile.TemporaryDirectory() as directory:
    target = Path(directory) / 'active_gateway'

    def write_many(index):
        for iteration in range(40):
            module.write_atomic(target, json.dumps({'writer': index, 'iteration': iteration}), 0o600)

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(write_many, range(16)))
    assert set(json.loads(target.read_text())) == {'writer', 'iteration'}
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(Path(directory).iterdir()) == [target]

print('Concurrent gateway configuration writes passed.')
