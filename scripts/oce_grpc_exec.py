#!/usr/bin/env python3
"""Read an OpenShell exec's terminal event without trusting its stdout.

The caller authenticates the gateway endpoint, token supplier, sandbox and
command. This adapter does not provision them or provide external fencing.
Raw sandbox output and credentials are never logged or returned.
"""
import base64
import binascii
import json
import os
import re
import selectors
import subprocess
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_STREAM = 2_000_000
STAGE = re.compile(rb'(?:^|\n)OCE installation: FAIL \(failed step: '
                   rb'(images|postgres|keycloak|callback-prepare|render|install|worker|tenant|model|'
                   rb'callback|console|bridge|harness|agent|agent-routes|oidc|oidc-users|unknown)\)\r?(?:\n|$)')


class ExecStreamError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExecExit:
    code: int
    failed_step: str | None = None


def terminal_event(raw, transport_status):
    """Return only a terminal RPC exit; partial or invalid streams fail closed."""
    if type(transport_status) is not int or transport_status != 0 or not isinstance(raw, bytes) or len(raw) > MAX_STREAM:
        raise ExecStreamError('execution stream is incomplete')
    try:
        text = raw.decode('utf-8')
        def unique(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError
                value[key] = item
            return value
        decoder = json.JSONDecoder(object_pairs_hook=unique)
        position, terminal, tail = 0, None, b""
        while position < len(text):
            while position < len(text) and text[position].isspace():
                position += 1
            if position == len(text):
                break
            event, position = decoder.raw_decode(text, position)
            if not isinstance(event, dict) or len(event) != 1 or terminal is not None:
                raise ValueError
            kind, payload = next(iter(event.items()))
            if kind in ('stdout', 'stderr'):
                if not isinstance(payload, dict) or set(payload) - {'data'} or not isinstance(payload.get('data', ''), str):
                    raise ValueError
                chunk = base64.b64decode(payload.get('data', ''), validate=True)
                if kind == 'stdout':
                    tail = (tail + chunk)[-4096:]
            elif kind == 'exit':
                if not isinstance(payload, dict) or set(payload) - {'exitCode', 'exit_code'} or len(payload) > 1:
                    raise ValueError
                code = payload.get('exitCode', payload.get('exit_code', 0))
                if type(code) is not int or not 0 <= code <= 255:
                    raise ValueError
                terminal = ExecExit(code)
            else:
                raise ValueError
        if terminal is None:
            raise ValueError
        match = STAGE.search(tail) if terminal.code else None
        return ExecExit(terminal.code, match.group(1).decode('ascii') if match else None)
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError, binascii.Error):
        raise ExecStreamError('execution stream is incomplete') from None


class GrpcExec:
    """Single authenticated exec stream; caller must never retry an unknown run."""
    def __init__(self, gateway_name, endpoint, token_supplier, binary='grpcurl', timeout=2760):
        if not isinstance(gateway_name, str) or not gateway_name or gateway_name == 'oce-tests' or not callable(token_supplier):
            raise ExecStreamError('invalid test gateway')
        try:
            parsed = urlsplit(endpoint)
            if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or
                    parsed.path not in ('', '/') or parsed.query or parsed.fragment or
                    not re.fullmatch(r'[A-Za-z0-9.-]+', parsed.hostname)):
                raise ValueError
            port = parsed.port or 443
        except (ValueError, TypeError):
            raise ExecStreamError('invalid test gateway endpoint') from None
        if type(timeout) is not int or not 1 <= timeout <= 3600:
            raise ExecStreamError('invalid execution timeout')
        self.gateway_name, self.address = gateway_name, parsed.hostname + ':' + str(port)
        self.token_supplier, self.binary, self.timeout = token_supplier, binary, timeout

    def _invoke(self, method, request, timeout):
        if method not in ('ExecSandbox', 'GetSandbox') or type(timeout) is not int or not 1 <= timeout <= self.timeout:
            raise ExecStreamError('invalid gateway request')
        try:
            token = self.token_supplier()
            if not isinstance(token, str) or not token or len(token) > 16000 or any(c in token for c in '\r\n\x00'):
                raise ValueError
            data = json.dumps(request, separators=(',', ':')).encode()
            if len(data) > 30000:
                raise ValueError
        except Exception:
            raise ExecStreamError('invalid gateway request') from None
        allowed = ('PATH', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
                   'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy')
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        env['OCE_EXEC_TOKEN'] = token
        args = [self.binary, '-expand-headers', '-H', 'authorization: Bearer ${OCE_EXEC_TOKEN}',
                '-max-time', str(timeout), '-d', '@', self.address, 'openshell.v1.OpenShell/' + method]
        proc, selector = None, None
        try:
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            proc.stdin.write(data)
            proc.stdin.close()
            selector = selectors.DefaultSelector()
            selector.register(proc.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + timeout
            output = bytearray()
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExecStreamError('gateway request timed out')
                for key, _ in selector.select(min(remaining, 1)):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    output.extend(chunk)
                    if len(output) > MAX_STREAM:
                        raise ExecStreamError('gateway response exceeds limit')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExecStreamError('gateway request timed out')
            return bytes(output), proc.wait(timeout=remaining)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise ExecStreamError('gateway request failed') from None
        finally:
            if selector is not None:
                selector.close()
            if proc is not None:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                if proc.stdin is not None and not proc.stdin.closed:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                if proc.stdout is not None:
                    proc.stdout.close()

    def exec(self, gateway, name, workdir, environment, command):
        if (gateway != self.gateway_name or not isinstance(name, str) or
                not re.fullmatch(r'oce-attempt-[a-z0-9-]{1,48}', name) or workdir != '/sandbox/oce-workspace' or
                not isinstance(environment, dict) or not isinstance(command, list) or
                not command or any(not isinstance(item, str) for item in command)):
            raise ExecStreamError('invalid execution request')
        request = {'workspace_scope': {'workspace': 'default'}, 'sandbox': name,
                   'command': command, 'workdir': workdir, 'environment': environment,
                   'execution_timeout': str(self.timeout - 30 if self.timeout > 30 else self.timeout) + 's',
                   'no_login_shell': True}
        output, status = self._invoke('ExecSandbox', request, self.timeout)
        return terminal_event(output, status)

    def get_sandbox(self, gateway, workspace, name):
        if (gateway != self.gateway_name or not isinstance(workspace, str) or
                not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,17}[a-z0-9])?', workspace) or
                not isinstance(name, str) or not re.fullmatch(r'oc-[0-9a-f]{16}', name)):
            raise ExecStreamError('invalid sandbox identity')
        output, status = self._invoke('GetSandbox', {'workspace_scope': {'workspace': workspace}, 'name': name},
                                      min(self.timeout, 30))
        try:
            if status != 0:
                raise ValueError
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError
                    result[key] = value
                return result
            response = json.loads(output, object_pairs_hook=unique)
            if not isinstance(response, dict) or set(response) - {'sandbox', 'serviceUrls', 'service_urls'} or not isinstance(response.get('sandbox'), dict):
                raise ValueError
            return response['sandbox']
        except (UnicodeError, ValueError, TypeError):
            raise ExecStreamError('sandbox response is invalid') from None
