#!/usr/bin/env python3
"""Remove secrets from text before it leaves the run (comments, PRs, fixer input).

Reads stdin, writes stdout.
- Exact values: every line of each file in OCE_REDACT_FILES (colon separated),
  every string value inside those files when they are JSON, and the value of
  every variable named in OCE_REDACT_VARS (space separated). Values shorter
  than 6 characters are skipped (too many false hits).
- Patterns: JWTs, Bearer tokens, PEM blocks, and key=value pairs whose key
  looks like a secret.
"""
import json
import os
import re
import sys

MIN = 6
PATTERNS = [
    (re.compile(r'-----BEGIN [A-Z ]+-----.*?-----END [A-Z ]+-----', re.S), '[REDACTED PEM]'),
    (re.compile(r'eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}'), '[REDACTED JWT]'),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), '[REDACTED GH TOKEN]'),
]
# Looser patterns. They also hit shell code such as client_secret="$(jq ...)",
# so the secret scan of the repository's own diffs skips them
# (OCE_REDACT_STRONG_ONLY=1). Run output always uses them.
WEAK = [
    (re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}'), r'\1[REDACTED]'),
    (re.compile(r'(?i)((?:client_secret|secret|password|passwd|token|api[_-]?key|access_key)'
                r'["\']?\s*[:=]\s*["\']?)[^\s"\',&]{4,}'), r'\1[REDACTED]'),
]


def json_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from json_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from json_strings(v)


def secret_values():
    vals = set()
    for path in filter(None, os.environ.get('OCE_REDACT_FILES', '').split(':')):
        try:
            text = open(path, encoding='utf-8', errors='replace').read()
        except OSError:
            continue
        vals.update(line.strip() for line in text.splitlines())
        vals.add(text.strip())
        try:
            vals.update(json_strings(json.loads(text)))
        except ValueError:
            pass
    for name in os.environ.get('OCE_REDACT_VARS', '').split():
        vals.add(os.environ.get(name, '').strip())
    return sorted((v for v in vals if len(v) >= MIN), key=len, reverse=True)


def redact(text, values):
    for v in values:
        text = text.replace(v, '[REDACTED]')
    patterns = PATTERNS if os.environ.get('OCE_REDACT_STRONG_ONLY') == '1' else PATTERNS + WEAK
    for rx, repl in patterns:
        text = rx.sub(repl, text)
    return text


def main():
    sys.stdout.write(redact(sys.stdin.read(), secret_values()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
