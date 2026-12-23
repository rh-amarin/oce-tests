#!/usr/bin/env python3
"""Bounded per-run EnMaaS relay; the upstream key stays in this trusted process.

Deploy only in a runner-controlled namespace inaccessible to the candidate,
with a per-run bearer, network policy, finite deadline and cleanup. This relay
is not an arbitrary HTTP forwarder and never follows upstream redirects.
"""
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import threading
import time

UPSTREAM = 'api.enmaas.devshift.net'
PATHS = {'/v1/responses', '/v1/chat/completions'}
MAX_REQUEST = 2_000_000
MAX_RESPONSE = 16_000_000
MAX_CALLS = 100


class RelayError(ValueError):
    pass


def _read_secret(path, limit):
    if not isinstance(path, str) or not os.path.isabs(path):
        raise RelayError('secret file path is invalid')
    try:
        raw = Path(path).read_bytes()
        if not raw or len(raw) > limit or b'\r' in raw or b'\n' in raw.rstrip(b'\n'):
            raise ValueError
        value = raw.rstrip(b'\n').decode('ascii')
        if not value or any(ord(c) < 33 or ord(c) > 126 for c in value):
            raise ValueError
        return value
    except (OSError, UnicodeError, ValueError):
        raise RelayError('secret is unavailable') from None


def request_upstream(path, payload, key):
    conn = http.client.HTTPSConnection(UPSTREAM, 443, timeout=120, context=ssl.create_default_context())
    try:
        conn.request('POST', path, body=payload,
                     headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                              'Accept': 'application/json, text/event-stream', 'Accept-Encoding': 'identity'})
        response = conn.getresponse()
        if response.status < 200 or response.status >= 300 or response.getheader('Content-Encoding', 'identity').lower() != 'identity':
            raise RelayError('upstream request failed')
        kind = (response.getheader('Content-Type') or '').split(';', 1)[0].strip().lower()
        if kind not in ('application/json', 'text/event-stream'):
            raise RelayError('upstream response type is invalid')
        body = response.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE or key.encode('ascii') in body:
            raise RelayError('upstream response is unsafe')
        return response.status, kind, body
    except (OSError, http.client.HTTPException):
        raise RelayError('upstream request failed') from None
    finally:
        conn.close()


class Relay:
    def __init__(self, token, key, deadline, backend=request_upstream):
        if not isinstance(token, str) or len(token) < 32 or not isinstance(key, str) or not key:
            raise RelayError('relay credential is invalid')
        if not isinstance(deadline, (float, int)) or not time.time() < deadline <= time.time() + 10800:
            raise RelayError('relay deadline is invalid')
        self.token, self.key, self.deadline, self.backend = token, key, deadline, backend
        self.lock = threading.Lock()
        self.calls = 0
        self.slots = threading.BoundedSemaphore(4)

    def authorize(self, header):
        if not isinstance(header, str) or len(header) > 1024 or not header.startswith('Bearer '):
            return False
        try:
            return hmac.compare_digest(header[7:].encode('ascii'), self.token.encode('ascii'))
        except UnicodeError:
            return False

    def take_call(self):
        with self.lock:
            if time.time() >= self.deadline or self.calls >= MAX_CALLS:
                return False
            self.calls += 1
            return True


def handler(relay):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *_):
            pass
        def reply(self, status, body, kind='application/json'):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True
        def do_GET(self):
            if self.path == '/healthz':
                self.reply(200, b'{"status":"ok"}')
            else:
                self.reply(404, b'{"error":"not found"}')
        def do_POST(self):
            self.connection.settimeout(15)
            if self.path not in PATHS:
                self.reply(404, b'{"error":"not found"}'); return
            if not relay.authorize(self.headers.get('Authorization')):
                self.reply(401, b'{"error":"unauthorized"}'); return
            if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                self.reply(400, b'{"error":"invalid request"}'); return
            try:
                raw_length = self.headers['Content-Length']
                if not raw_length.isascii() or not raw_length.isdigit():
                    raise ValueError
                length = int(raw_length)
                if length < 1 or length > MAX_REQUEST:
                    raise ValueError
                body = self.rfile.read(length)
                if len(body) != length or not isinstance(json.loads(body), dict):
                    raise ValueError
            except (ValueError, UnicodeError, OSError, socket.timeout):
                self.reply(400, b'{"error":"invalid request"}'); return
            if not relay.take_call() or not relay.slots.acquire(blocking=False):
                self.reply(429, b'{"error":"relay unavailable"}'); return
            try:
                status, kind, data = relay.backend(self.path, body, relay.key)
                if not isinstance(data, bytes) or len(data) > MAX_RESPONSE or relay.key.encode('ascii') in data:
                    raise RelayError('unsafe response')
                self.reply(status, data, kind)
            except Exception:
                self.reply(502, b'{"error":"upstream unavailable"}')
            finally:
                relay.slots.release()
    return Handler



class LimitedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, request_handler):
        super().__init__(address, request_handler)
        self.connections = threading.BoundedSemaphore(16)

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        # Never log request bodies, headers, or authentication values.
        pass

def main():
    try:
        token = _read_secret(os.environ['OCE_PROXY_TOKEN_FILE'], 1024)
        key = _read_secret(os.environ['OCE_PROXY_UPSTREAM_KEY_FILE'], 16384)
        deadline = int(os.environ['OCE_PROXY_DEADLINE_UNIX'])
        relay = Relay(token, key, deadline)
        server = LimitedServer(('0.0.0.0', 8080), handler(relay))
        server.serve_forever(poll_interval=0.5)
    except (KeyError, ValueError, OSError):
        print('Inference relay could not start.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
