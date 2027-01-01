#!/usr/bin/env python3
"""Read the OCE test issue form and print validated settings.

The issue body is untrusted. Every field is checked against a strict pattern.
A field that fails its check stops the run; nothing is guessed or evaluated.

Usage: parse-issue.py BODY_FILE  -> prints KEY=VALUE lines (safe for $GITHUB_ENV)
Exit 0 on success, 2 when a field is invalid.
"""
import re
import sys

# Form heading -> (variable, pattern, default)
FIELDS = {
    'oce image channel': ('OCE_CHANNEL', r'[a-z0-9][a-z0-9._-]{0,31}', 'latest'),
    'oce commit': ('OCE_COMMIT', r'[0-9a-f]{7,40}', ''),
    'build custom oce images': ('OCE_CUSTOM_BUILD', r'yes|no', 'no'),
    'envoy version': ('ENVOY_VERSION', r'latest|v[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}', ''),
    'sso users': ('OCE_SSO_USERS', None, ''),
    # Test of the fixer itself: apply tests/fixtures/planted-bug.patch first.
    'planted test bug': ('OCE_PLANT_BUG', r'yes|no|verification', 'no'),
    # yes = do not delete the install after the test (label agent/keep-install).
    'keep the install': ('OCE_KEEP', r'yes|no', 'no'),
}
EMAIL = re.compile(r'[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}')
EMPTY = {'', '_no response_', 'none', '-'}
MAX_USERS = 10


def sections(body):
    out, key = {}, None
    for line in body.splitlines():
        m = re.match(r'^###\s+(.+?)\s*$', line)
        if m:
            key = m.group(1).strip().lower()
            out[key] = []
        elif key is not None:
            out[key].append(line)
    return {k: '\n'.join(v).strip() for k, v in out.items()}


def parse(body):
    """Returns (settings dict, list of errors)."""
    found, errors, settings = sections(body), [], {}
    for heading, (var, pattern, default) in FIELDS.items():
        raw = found.get(heading, '')
        value = '' if raw.lower() in EMPTY else raw
        if var in ('OCE_PLANT_BUG', 'OCE_KEEP', 'OCE_CUSTOM_BUILD'):
            value = value.lower()
        if var == 'OCE_SSO_USERS':
            users = value.replace(',', ' ').split()
            if len(users) > MAX_USERS:
                errors.append(f'{heading}: at most {MAX_USERS} emails')
            bad = [u for u in users if not EMAIL.fullmatch(u)]
            if bad:
                errors.append(f'{heading}: {len(bad)} value(s) are not email addresses')
            settings[var] = ' '.join(users)
            continue
        if value and not re.fullmatch(pattern, value):
            errors.append(f'{heading}: value does not match {pattern}')
            continue
        settings[var] = value or default
    if settings.get('OCE_COMMIT') and settings.get('OCE_CHANNEL') not in ('', 'latest'):
        errors.append('give either an OCE commit or a channel, not both')
    if settings.get('OCE_CUSTOM_BUILD') == 'yes' and not settings.get('OCE_COMMIT'):
        errors.append('custom image builds require an OCE commit')
    if settings.get('OCE_PLANT_BUG') == 'verification':
        # Reuse every publication and merge veto for validation runs.
        settings['OCE_PLANT_BUG'] = 'yes'
        settings['OCE_VERIFY_FIXTURE'] = 'yes'
    return settings, errors


def main():
    body = open(sys.argv[1], encoding='utf-8', errors='replace').read()[:20000]
    settings, errors = parse(body)
    if errors:
        for e in errors:
            print(f'invalid input: {e}', file=sys.stderr)
        return 2
    for k, v in settings.items():
        print(f'{k}={v}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
