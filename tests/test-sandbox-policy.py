#!/usr/bin/env python3
"""Check that the policy admits only the oce-test ingress hosts we use."""
from fnmatch import fnmatchcase
from pathlib import Path
import re

text = (Path(__file__).resolve().parents[1] / '.fullsend/policies/oce-install.yaml').read_text()
patterns = re.findall(r'host:\s*"([^"\n]*containers\.appdomain\.cloud)"', text)


def matches(pattern, host):
    p, h = pattern.split('.'), host.split('.')
    return len(p) == len(h) and all(fnmatchcase(label, part) for part, label in zip(p, h))


domain = 'oce-test-4c28435107377e996c6eb39230b7bcf5-0000.us-east.containers.appdomain.cloud'
for label in ('fs123-console', 'fs123-occ', 'agent-123'):
    assert any(matches(p, f'{label}.{domain}') for p in patterns), label
assert not any(matches(p, 'console.other-cluster.us-east.containers.appdomain.cloud') for p in patterns)
print('sandbox policy admits oce-test ingress and excludes other clusters')
