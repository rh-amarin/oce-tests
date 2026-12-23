#!/usr/bin/env python3
"""Build secret-free Kubernetes objects for a per-attempt inference relay.

The caller authenticates the installer revision, cluster domain and egress IPs,
creates the namespace/Secret using protected credentials, and owns cleanup.
These objects alone do not authenticate the caller or enforce worker fencing.
"""
import hashlib
import ipaddress
import re
import time

IMAGE = 'quay.io/amarin/hypershell-oce@sha256:d860fd1d5818925db0c80f9d95156fd25c0e2bd2622b332dd36af155ee250121'
DOMAIN = re.compile(r'^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$')
HEX = re.compile(r'^[0-9a-f]{64}$')


class RelayResourcesError(ValueError):
    pass


def build(execution_id, domain, dns_ip, upstream_ips, source, source_sha256, deadline, now=None):
    if not isinstance(execution_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,120}', execution_id):
        raise RelayResourcesError('invalid execution identity')
    if (not isinstance(domain, str) or len(domain) > 200 or not DOMAIN.fullmatch(domain) or
            any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                for label in domain.split('.'))):
        raise RelayResourcesError('invalid ingress domain')
    if (not isinstance(source, str) or not source or len(source.encode('utf-8')) > 150_000 or
            not isinstance(source_sha256, str) or not HEX.fullmatch(source_sha256) or
            hashlib.sha256(source.encode('utf-8')).hexdigest() != source_sha256):
        raise RelayResourcesError('relay source does not match the protected revision')
    if type(deadline) is not int or not (int(now or time.time()) < deadline <= int(now or time.time()) + 10800):
        raise RelayResourcesError('invalid relay deadline')
    try:
        dns = str(ipaddress.IPv4Address(dns_ip))
        if not isinstance(upstream_ips, list) or not 1 <= len(upstream_ips) <= 16:
            raise ValueError
        addresses = sorted({str(ipaddress.IPv4Address(value)) for value in upstream_ips})
        if (ipaddress.IPv4Address(dns).is_unspecified or ipaddress.IPv4Address(dns).is_multicast or
                not addresses or any(not ipaddress.IPv4Address(ip).is_global for ip in addresses)):
            raise ValueError
    except (ValueError, TypeError):
        raise RelayResourcesError('invalid network destinations') from None
    suffix = hashlib.sha256(execution_id.encode()).hexdigest()[:16]
    namespace = 'oce-relay-' + suffix
    host = namespace + '.' + domain
    if len(host) > 253:
        raise RelayResourcesError('relay hostname is too long')
    label = {'app': 'oce-inference-relay'}
    metadata = {'namespace': namespace}
    objects = [
        {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': dict(metadata, name='relay-code'),
         'data': {'oce_inference_proxy.py': source}},
        {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': dict(metadata, name='relay'),
         'spec': {'replicas': 1, 'selector': {'matchLabels': label},
                  'template': {'metadata': {'labels': label}, 'spec': {
                      'automountServiceAccountToken': False,
                      'containers': [{'name': 'relay', 'image': IMAGE,
                          'command': ['python3', '-B', '-I', '/app/oce_inference_proxy.py'],
                          'ports': [{'containerPort': 8080}],
                          'env': [{'name': 'OCE_PROXY_TOKEN_FILE', 'value': '/secrets/token'},
                                  {'name': 'OCE_PROXY_UPSTREAM_KEY_FILE', 'value': '/secrets/upstream'},
                                  {'name': 'OCE_PROXY_DEADLINE_UNIX', 'value': str(deadline)}],
                          'volumeMounts': [{'name': 'code', 'mountPath': '/app', 'readOnly': True},
                                           {'name': 'secrets', 'mountPath': '/secrets', 'readOnly': True}],
                          'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                              'runAsNonRoot': True, 'capabilities': {'drop': ['ALL']}},
                          'resources': {'requests': {'cpu': '50m', 'memory': '64Mi'},
                                        'limits': {'cpu': '500m', 'memory': '256Mi'}},
                          'readinessProbe': {'httpGet': {'path': '/healthz', 'port': 8080},
                                             'periodSeconds': 5}}],
                      'volumes': [{'name': 'code', 'configMap': {'name': 'relay-code'}},
                                  {'name': 'secrets', 'secret': {'secretName': 'relay-secrets'}}]}}}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': dict(metadata, name='relay'),
         'spec': {'selector': label, 'ports': [{'name': 'http', 'port': 8080, 'targetPort': 8080}]}},
        {'apiVersion': 'route.openshift.io/v1', 'kind': 'Route', 'metadata': dict(metadata, name='relay'),
         'spec': {'host': host, 'to': {'kind': 'Service', 'name': 'relay'}, 'port': {'targetPort': 'http'},
                  'tls': {'termination': 'edge', 'insecureEdgeTerminationPolicy': 'Redirect'}}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': dict(metadata, name='relay-isolation'),
         'spec': {'podSelector': {'matchLabels': label}, 'policyTypes': ['Ingress', 'Egress'],
                  'ingress': [{'from': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'openshift-ingress'}}}],
                               'ports': [{'protocol': 'TCP', 'port': 8080}]}],
                  'egress': [{'to': [{'ipBlock': {'cidr': ip + '/32'}} for ip in addresses],
                              'ports': [{'protocol': 'TCP', 'port': 443}]},
                             {'to': [{'ipBlock': {'cidr': dns + '/32'}},
                                     {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'openshift-dns'}}}],
                              'ports': [{'protocol': 'UDP', 'port': 53}, {'protocol': 'TCP', 'port': 53},
                                        {'protocol': 'UDP', 'port': 5353}, {'protocol': 'TCP', 'port': 5353}]}]}}
    ]
    # Enforce isolation before a pod can start.
    objects.sort(key=lambda item: {'NetworkPolicy': 0, 'ConfigMap': 1, 'Service': 2, 'Route': 3, 'Deployment': 4}[item['kind']])
    return {'namespace': namespace, 'host': host, 'objects': {'apiVersion': 'v1', 'kind': 'List', 'items': objects}}
