"""Private Moizvonki inbox behind nginx. No SMS or implicit CRM writes."""
import hashlib
import hmac
import json
import os
import socketserver
import sqlite3
from http.server import BaseHTTPRequestHandler
from pathlib import Path

DB = Path("/var/lib/oisha-calls/inbox.sqlite3")


def normalize(body):
    meta, event = body["webhook"], body["event"]
    action = meta["action"]
    if action not in ("call.start", "call.finish") or not event["client_number"]:
        raise ValueError
    if str(event["direction"]) not in ("0", "1"):
        raise ValueError
    identifier = event.get("db_call_id") if action == "call.finish" else event.get("event_pbx_call_id")
    if action == "call.finish":
        if str(event["answered"]) not in ("0", "1") or int(event["duration"]) < 0:
            raise ValueError
    if not identifier:
        identifier = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
    return json.dumps([meta["account_id"], meta["user_id"], action, identifier])


def enqueue(db, body):
    key = normalize(body)
    with sqlite3.connect(db, timeout=5) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS inbox (
            id TEXT PRIMARY KEY, received TEXT DEFAULT CURRENT_TIMESTAMP,
            payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending')""")
        result = con.execute("INSERT OR IGNORE INTO inbox(id,payload) VALUES (?,?)",
                             (key, json.dumps(body)))
        return result.rowcount == 1


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/receive" or not hmac.compare_digest(
            self.headers.get("X-Webhook-Secret", "").encode(), self.server.expected
        ):
            return self.send_error(403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 65536:
                return self.send_error(413)
            body = json.loads(self.rfile.read(size))
            enqueue(DB, body)
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            return self.send_error(400)
        except sqlite3.Error:
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")


if __name__ == "__main__":
    expected = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "hook").read_bytes().strip()
    if len(expected) < 32:
        raise SystemExit("Missing credential")
    path = "/run/oisha-calls/inbox.sock"
    Path(path).unlink(missing_ok=True)
    with socketserver.UnixStreamServer(path, Handler) as server:
        server.expected = expected
        os.chmod(path, 0o660)
        server.serve_forever()
