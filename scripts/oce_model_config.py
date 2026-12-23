#!/usr/bin/env python3
"""Validate the model relay host against the cluster ingress domain."""
import re
import sys

DEFAULT = 'api.enmaas.devshift.net'


def host(proxy_host, domain):
    if not proxy_host:
        return DEFAULT
    if (not isinstance(proxy_host, str) or not isinstance(domain, str) or not domain or
            len(proxy_host) > 253 or not proxy_host.endswith('.' + domain)):
        raise ValueError('invalid relay host')
    name = proxy_host[:-(len(domain) + 1)]
    if not re.fullmatch(r'oce-relay-[0-9a-f]{16}', name):
        raise ValueError('invalid relay host')
    if any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
           for label in domain.split('.')):
        raise ValueError('invalid ingress domain')
    return proxy_host


def main():
    try:
        if len(sys.argv) != 3:
            raise ValueError
        print(host(sys.argv[1], sys.argv[2]))
    except ValueError:
        print('Invalid inference relay host.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
