"""Authenticated, persistent amoCRM ingress. Single worker, local upstream only."""
import hashlib
import hmac
import http.client
import os
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote, urlsplit

DB = "/var/lib/oisha-amo/inbox.db"
PATHS = ("/webhook/amocrm", "/webhook/amocrm/tasks", "/api/amocrm/tasks/webhook")


def initialize():
    with closing(sqlite3.connect(DB)) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS inbox(
            id INTEGER PRIMARY KEY, digest TEXT UNIQUE, path TEXT, mime TEXT,
            payload BLOB, received INTEGER, delivered INTEGER, attempts INTEGER DEFAULT 0,
            retry INTEGER DEFAULT 0, status INTEGER)""")


def enqueue(path, mime, body):
    digest = hashlib.sha256(path.encode() + b"\0" + mime.encode() + b"\0" + body).hexdigest()
    now = int(time.time())
    with closing(sqlite3.connect(DB)) as conn, conn:
        conn.execute("DELETE FROM inbox WHERE delivered < ?", (now - 3600,))
        conn.execute("INSERT OR IGNORE INTO inbox(digest,path,mime,payload,received) VALUES(?,?,?,?,?)",
                     (digest, path, mime, body, now))


def forward(path, mime, body):
    with closing(http.client.HTTPConnection("127.0.0.1", 8080, timeout=45)) as client:
        dest = path + "?token=" + quote(os.environ["AMOCRM_WEBHOOK_SECRET"], safe="")
        client.request("POST", dest, body, {"Content-Type": mime})
        return client.getresponse().status


def drain_one():
    now = int(time.time())
    with closing(sqlite3.connect(DB)) as conn, conn:
        row = conn.execute("SELECT id,path,mime,payload,attempts FROM inbox "
                           "WHERE delivered IS NULL AND retry<=? ORDER BY id LIMIT 1", (now,)).fetchone()
        if not row:
            return False
        key, path, mime, body, attempts = row
        try:
            code = forward(path, mime, body)
        except (OSError, http.client.HTTPException):
            code = 0
        if code == 200:
            conn.execute("UPDATE inbox SET delivered=?,payload=NULL,status=200 WHERE id=?",
                         (int(time.time()), key))
        else:
            delay = min(300, 2 ** min(attempts + 1, 9))
            conn.execute("UPDATE inbox SET attempts=attempts+1,retry=?,status=? WHERE id=?",
                         (int(time.time()) + delay, code, key))
        return code == 200


def worker():
    while True:
        try:
            time.sleep(0.1 if drain_one() else 1)
        except Exception as exc:
            print(type(exc).__name__, flush=True)
            time.sleep(5)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        url = urlsplit(self.path)
        token = parse_qs(url.query).get("token", [""])[0]
        if url.path not in PATHS or not hmac.compare_digest(token.encode(), self.server.expected):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            mime = self.headers.get("Content-Type", "")
            if not 0 < size <= 2_097_152 or "\n" in mime or "\r" in mime:
                raise ValueError
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            enqueue(url.path, mime, body)
        except ValueError:
            return self.send_error(400)
        except sqlite3.Error:
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")


if __name__ == "__main__":
    expected = os.environ["AMOCRM_WEBHOOK_SECRET"].encode()
    if not expected:
        raise SystemExit(1)
    initialize()
    HTTPServer.request_queue_size = 128
    with HTTPServer(("127.0.0.1", 18943), Handler) as server:
        server.expected = expected
        threading.Thread(target=worker, daemon=True).start()
        server.serve_forever()
