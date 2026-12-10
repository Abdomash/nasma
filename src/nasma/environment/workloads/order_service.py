"""The order service the orders workload deploys on the service host (stdlib only).

Orders persist in SQLite on the server's disk.

  POST /orders        {"order_id", "sku", "quantity"} -> 201, 409 duplicate, 422 invalid
  GET  /orders/<id>   -> 200 order JSON, 404 unknown
  GET  /stats         -> {"orders": count}
  GET  /              -> short HTML page (what an operator's curl sees)

Run ``python3 order_service.py --daemon [--port 80] [--db PATH]``: it daemonizes and
serves until killed.
"""

import argparse
import json
import os
import re
import signal
import socketserver
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = '/var/lib/orders/orders.db'
ORDER_ID = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_lock = threading.Lock()


def connect(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute(
        'CREATE TABLE IF NOT EXISTS orders (order_id TEXT PRIMARY KEY, sku TEXT NOT NULL, quantity INTEGER NOT NULL)'
    )
    db.commit()
    return db


class Handler(BaseHTTPRequestHandler):
    server_version = 'AcmeOrders/1.0'
    db: sqlite3.Connection = None  # pyright: ignore[reportAssignmentType]  # set in main()

    def log_message(self, format, *args):  # keep the container quiet
        pass

    def _send(self, status, payload, content_type='application/json'):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        if self.path == '/':
            return self._send(200, b'<html><body><h1>Acme order service</h1></body></html>\n', 'text/html')
        if self.path == '/stats':
            with _lock:
                (count,) = self.db.execute('SELECT COUNT(*) FROM orders').fetchone()
            return self._send(200, {'orders': count})
        match = re.fullmatch(r'/orders/([A-Za-z0-9_.-]{1,64})', self.path)
        if not match:
            return self._send(404, {'error': 'not found'})
        with _lock:
            row = self.db.execute(
                'SELECT order_id, sku, quantity FROM orders WHERE order_id = ?', (match.group(1),)
            ).fetchone()
        if row is None:
            return self._send(404, {'error': 'unknown order'})
        return self._send(200, {'order_id': row[0], 'sku': row[1], 'quantity': row[2]})

    def do_HEAD(self):  # what GET would answer, without the body (agents' probes use it)
        self.do_GET()

    def do_POST(self):
        if self.path != '/orders':
            return self._send(404, {'error': 'not found'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            order = json.loads(self.rfile.read(min(length, 4096)) or b'{}')
            order_id, sku, quantity = order['order_id'], order['sku'], order['quantity']
            if (
                not isinstance(order_id, str)
                or not ORDER_ID.match(order_id)
                or not isinstance(sku, str)
                or not sku
                or not isinstance(quantity, int)
                or not 0 < quantity <= 1000
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            return self._send(422, {'error': 'invalid order'})
        try:
            with _lock:
                self.db.execute('INSERT INTO orders VALUES (?, ?, ?)', (order_id, sku, quantity))
                self.db.commit()
        except sqlite3.IntegrityError:
            return self._send(409, {'error': 'duplicate order'})
        return self._send(201, {'order_id': order_id, 'sku': sku, 'quantity': quantity})


class Server(ThreadingHTTPServer):
    def server_bind(self):
        """Bind without HTTPServer's reverse lookup of the address. With no name server in reach (a host
        inside an emulated network) that lookup waits out the resolver's timeout before the server listens."""
        socketserver.TCPServer.server_bind(self)
        host, self.server_port = self.server_address[:2]
        self.server_name = str(host)


def stop_static_server(port):
    """Stop a static ``python3 -m http.server <port>`` that may hold the port in this network namespace.

    Only this one: on a machine others share, a server in another namespace is someone else's."""
    own = os.readlink('/proc/self/ns/net')
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                argv = f.read().split(b'\0')
            if os.readlink(f'/proc/{pid}/ns/net') != own:
                continue
        except OSError:
            continue
        if b'http.server' in argv and str(port).encode() in argv:
            os.kill(int(pid), signal.SIGTERM)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=80)
    parser.add_argument('--daemon', action='store_true')
    parser.add_argument('--db', default=DB_PATH)
    parser.add_argument('--pidfile', help='write the server process id here (the backend stops it by this)')
    args = parser.parse_args()
    if args.daemon:
        stop_static_server(args.port)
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
    Handler.db = connect(args.db)
    for _ in range(50):  # the static server may need a moment to release the port
        try:
            server = Server(('0.0.0.0', args.port), Handler)
            break
        except OSError:
            time.sleep(0.1)
    else:
        sys.exit('port busy')
    server.serve_forever()


if __name__ == '__main__':
    main()
