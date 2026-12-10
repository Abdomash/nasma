"""The social app's servers (stdlib only; copied to the hosts and run there).

One program, two roles (``both`` serves everything from one host):

origin (the app server)
  GET  /feed?user=<id>  -> {"user", "items": [{"post", "thumb"}, ...]}
  POST /posts           {"id", "user", "caption"} -> 201, 409 duplicate, 422 invalid
  GET  /posts/<id>      -> 200 the post, 404 unknown
  GET  /posts           -> {"ids": [...]}
  POST /chat            {"from", "to", "text"} -> 201

edge (the edge cache)
  GET  /thumb/<n>       -> 4 KB image bytes
  GET  /reel/<n>        -> 64 KB video bytes

both
  GET  /health          -> {"ok": true, "role"}
  GET  /metrics         -> {"role", "requests", "errors"} (running totals, not counting /metrics)
  GET  /                -> a short HTML page

Media bytes are a pure function of their name (``media()``), so a client can
check what it received. Run ``python3 service.py --role origin --port 8080 --daemon``.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

POST_ID = re.compile(r'^[A-Za-z0-9_.-]{1,80}$')
SIZES = {'thumb': 4096, 'reel': 65536}


def media(kind, n):
    """The bytes of thumbnail or reel *n* (the client repeats this to check them)."""
    block = hashlib.sha256(f'{kind}:{n}'.encode()).digest()
    size = SIZES[kind]
    return (block * (size // len(block) + 1))[:size]


class State:
    def __init__(self, role, store=None):
        self.role = role
        self.lock = threading.Lock()
        self.requests = 0
        self.errors = 0
        self.posts = {}
        self.chats = 0
        self.store = store  # a file each stored post is appended to, read by the workload on this host
        if store and os.path.exists(store):  # a restarted server serves what it stored before
            with open(store) as f:
                for line in f:
                    if line.strip():
                        post = json.loads(line)
                        self.posts[post['id']] = post

    def keep(self, post):
        """Store *post* (with the lock held): in memory, and in the store file before anyone is told."""
        self.posts[post['id']] = post
        if self.store:
            with open(self.store, 'a') as f:
                f.write(json.dumps(post) + '\n')


class Handler(BaseHTTPRequestHandler):
    server_version = 'SocialApp/1.0'
    state: State = None  # pyright: ignore[reportAssignmentType]  # set in main()

    def log_message(self, format, *args):
        pass

    def _send(self, status, payload, content_type='application/json', count=True):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        if count:
            with self.state.lock:
                self.state.requests += 1
                self.state.errors += status >= 400
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self):
        length = int(self.headers.get('Content-Length', '0'))
        data = json.loads(self.rfile.read(min(length, 8192)) or b'{}')
        if not isinstance(data, dict):
            raise ValueError
        return data

    def do_GET(self):
        url = urlparse(self.path)
        path, role, st = url.path, self.state.role, self.state
        if path == '/metrics':
            with st.lock:
                totals = {'role': role, 'requests': st.requests, 'errors': st.errors}
            return self._send(200, totals, count=False)
        if path == '/health':
            return self._send(200, {'ok': True, 'role': role})
        if path == '/':
            return self._send(200, f'<html><body><h1>Social app ({role})</h1></body></html>\n'.encode(), 'text/html')
        if role in ('origin', 'both'):
            if path == '/feed':
                user = (parse_qs(url.query).get('user') or ['guest'])[0][:40]
                with st.lock:
                    latest = list(st.posts)[-5:]
                items = [{'post': p, 'thumb': (i * 7) % 50 + 1} for i, p in enumerate(latest)]
                items += [{'post': f'featured-{i}', 'thumb': i} for i in range(1, 4)]
                return self._send(200, {'user': user, 'items': items})
            if path == '/posts':
                with st.lock:
                    ids = sorted(st.posts)
                return self._send(200, {'ids': ids})
            match = re.fullmatch(r'/posts/([A-Za-z0-9_.-]{1,80})', path)
            if match:
                with st.lock:
                    post = st.posts.get(match.group(1))
                return self._send(200, post) if post else self._send(404, {'error': 'unknown post'})
        if role in ('edge', 'both'):
            match = re.fullmatch(r'/(thumb|reel)/(\d{1,4})', path)
            if match:
                kind = match.group(1)
                return self._send(
                    200, media(kind, int(match.group(2))), 'image/jpeg' if kind == 'thumb' else 'video/mp4'
                )
        return self._send(404, {'error': 'not found'})

    def do_HEAD(self):  # what GET would answer, without the body (agents' probes use it)
        self.do_GET()

    def do_POST(self):
        st = self.state
        if st.role == 'edge' or self.path not in ('/posts', '/chat'):
            return self._send(404, {'error': 'not found'})
        try:
            data = self._json()
        except (ValueError, json.JSONDecodeError):
            return self._send(422, {'error': 'invalid JSON'})
        if self.path == '/chat':
            if not all(isinstance(data.get(k), str) and data[k] for k in ('from', 'to', 'text')):
                return self._send(422, {'error': 'invalid message'})
            with st.lock:
                st.chats += 1
            return self._send(201, {'delivered': True})
        post = {k: data.get(k) for k in ('id', 'user', 'caption')}
        if not isinstance(post['id'], str) or not POST_ID.match(post['id']) or not isinstance(post['user'], str):
            return self._send(422, {'error': 'invalid post'})
        with st.lock:
            if post['id'] in st.posts:
                duplicate = True
            else:
                duplicate = False
                st.keep(post)
        return self._send(409, {'error': 'duplicate post'}) if duplicate else self._send(201, post)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--role', choices=['origin', 'edge', 'both'], required=True)
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--daemon', action='store_true')
    parser.add_argument('--store', help='append each stored post to this file, as a JSON line')
    parser.add_argument('--pidfile', help='write the server process id here (the backend stops it by this)')
    args = parser.parse_args()
    Handler.state = State(args.role, args.store)
    for _ in range(50):
        try:
            server = ThreadingHTTPServer(('0.0.0.0', args.port), Handler)
            break
        except OSError:
            time.sleep(0.1)
    else:
        sys.exit('port busy')
    if args.daemon:  # bind first, so the caller knows the port is served when we return
        if os.fork():
            os._exit(0)
        os.setsid()
        if os.fork():
            os._exit(0)
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
    if args.pidfile:
        with open(args.pidfile, 'w') as f:
            f.write(str(os.getpid()))
    server.serve_forever()


if __name__ == '__main__':
    main()
