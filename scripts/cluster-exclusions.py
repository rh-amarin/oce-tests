#!/usr/bin/env python3
"""Build OCE's excluded CIDRs from a trusted OpenShift network and node listing."""
import ipaddress
import json
import sys


def exclusions(network, nodes):
    try:
        spec = network['spec']
        pod_ranges = [item['cidr'] for item in spec['clusterNetwork']]
        service_ranges = spec['serviceNetwork']
        items = nodes['items']
        if not pod_ranges or not service_ranges or not items:
            raise ValueError('incomplete network inventory')
        ranges = [ipaddress.ip_network(value, strict=True) for value in pod_ranges + service_ranges]
        if any(value.prefixlen == 0 for value in ranges):
            raise ValueError('invalid network inventory')
        result = {str(value) for value in ranges}
        for node in items:
            addresses = node['status']['addresses']
            internal = [item['address'] for item in addresses if item['type'] == 'InternalIP']
            if not internal:
                raise ValueError('node lacks an internal address')
            for item in addresses:
                if item['type'] in ('InternalIP', 'ExternalIP'):
                    address = ipaddress.ip_address(item['address'])
                    result.add(str(ipaddress.ip_network(f'{address}/{address.max_prefixlen}')))
            node_spec = node.get('spec', {})
            node_pods = node_spec.get('podCIDRs') or ([node_spec['podCIDR']] if node_spec.get('podCIDR') else [])
            for value in node_pods:
                pod = ipaddress.ip_network(value, strict=True)
                if not any(pod.version == item.version and pod.subnet_of(item) for item in ranges[:len(pod_ranges)]):
                    raise ValueError('node pod range is outside cluster inventory')
        output = json.dumps(sorted(result), separators=(',', ':'))
        if len(output) > 7000:
            raise ValueError('network inventory is too large')
        return output
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError('incomplete or invalid cluster network inventory') from error


def main():
    try:
        with open(sys.argv[1], encoding='utf-8') as stream:
            network = json.load(stream)
        with open(sys.argv[2], encoding='utf-8') as stream:
            nodes = json.load(stream)
        print(exclusions(network, nodes))
    except (OSError, ValueError, IndexError):
        print('could not determine complete cluster network exclusions', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
