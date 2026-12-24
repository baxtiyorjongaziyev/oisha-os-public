"""OAuth-protected Gemini access to the sales Task topic."""

import argparse
import functools
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from html import escape
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from src.services.core.telegram_mcp.gemini_task import register_task_tools

SCOPE = "sales.task.read"
MCP_PATH = "/gemini-telegram/mcp"
PAIR_PATH = "/gemini-telegram/approval"
ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
UNPAIRED_CLIENT_TTL = 86400
PENDING_TTL = 15 * 60
GOOGLE_CALLBACKS = {
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
}


@functools.lru_cache(maxsize=2048)
def _lookup_key(salt, key):
    # Keys are high-entropy random tokens / client IDs; a slow KDF with a
    # per-store random salt keeps them out of the store in plaintext
    # (deterministic for lookups).
    return hashlib.pbkdf2_hmac("sha256", key.encode(), salt, 600000).hex()


def valid_callback(uri):
    parts = urlsplit(str(uri))
    return (parts.scheme == "https" and parts.netloc in GOOGLE_CALLBACKS
            and parts.path.startswith(("/r/", "/a/")) and not parts.fragment)


class OAuthStore:
    def __init__(self, path, origin):
        self.path = path
        self.origin = origin
        self.resource = origin + MCP_PATH
        with self.db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS oauth (kind TEXT, key TEXT, value TEXT, "
                         "expires INTEGER, PRIMARY KEY (kind, key))")
            conn.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value BLOB)")
            conn.execute("INSERT OR IGNORE INTO meta VALUES ('salt', ?)", (secrets.token_bytes(16),))
            self.salt = bytes(conn.execute("SELECT value FROM meta WHERE name = 'salt'").fetchone()[0])

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def put(self, kind, key, value, ttl, conn=None):
        if conn is None:
            with self.db() as connection:
                self.put(kind, key, value, ttl, connection)
            return
        now = int(time.time())
        conn.execute("DELETE FROM oauth WHERE expires <= ?", (now,))
        conn.execute("INSERT INTO oauth VALUES (?, ?, ?, ?)",
                     (kind, _lookup_key(self.salt, key), json.dumps(value), now + ttl))

    def read(self, kind, key, *, consume=False, conn=None):
        if conn is None:
            with self.db() as connection:
                return self.read(kind, key, consume=consume, conn=connection)
        args = (kind, _lookup_key(self.salt, key), int(time.time()))
        if consume:
            row = conn.execute(
                "DELETE FROM oauth WHERE kind = ? AND key = ? AND expires > ? RETURNING value", args
            ).fetchone()
        else:
            row = conn.execute("SELECT value FROM oauth WHERE kind = ? AND key = ? AND expires > ?", args).fetchone()
        return json.loads(row[0]) if row else None

    async def get_client(self, client_id):
        value = self.read("client", client_id)
        return OAuthClientInformationFull.model_validate(value) if value else None

    async def register_client(self, client_info):
        if not client_info.redirect_uris or not all(map(valid_callback, client_info.redirect_uris)):
            raise RegistrationError("invalid_redirect_uri", "Only Gemini callbacks are accepted")
        if not client_info.client_secret:
            raise RegistrationError("invalid_client_metadata", "A confidential client is required")
        self.put("client", client_info.client_id, client_info.model_dump(mode="json"), UNPAIRED_CLIENT_TTL)

    async def authorize(self, client, params):
        if not valid_callback(params.redirect_uri) or params.resource not in (None, self.resource):
            raise AuthorizeError("invalid_request", "Invalid callback or resource")
        if set(params.scopes or [SCOPE]) != {SCOPE}:
            raise AuthorizeError("invalid_scope", "Only Task read access is available")
        key = secrets.token_urlsafe(24)
        self.put("pending", key, {"client_id": client.client_id, **params.model_dump(mode="json")}, PENDING_TTL)
        return self.origin + PAIR_PATH + "?" + urlencode({"request": key})

    def approve(self, key):
        with self.db() as conn:
            pending = self.read("pending", key, consume=True, conn=conn)
            if pending is None:
                return False
            self.put("approved", key, pending, 180, conn)
            return True

    def approval_response(self, key):
        with self.db() as conn:
            approved = self.read("approved", key, consume=True, conn=conn)
            if approved is None:
                return None
            code = secrets.token_urlsafe(32)
            self.put("code", code, {
                "scopes": [SCOPE], "expires_at": time.time() + 60,
                "client_id": approved["client_id"], "redirect_uri": approved["redirect_uri"],
                "redirect_uri_provided_explicitly": approved["redirect_uri_provided_explicitly"],
                "code_challenge": approved["code_challenge"], "resource": self.resource,
            }, 60, conn)
        uri = urlsplit(approved["redirect_uri"])
        query = parse_qsl(uri.query, keep_blank_values=True) + [("code", code)]
        if approved["state"] is not None:
            query.append(("state", approved["state"]))
        return urlunsplit(uri._replace(query=urlencode(query)))

    async def load_authorization_code(self, client, authorization_code):
        value = self.read("code", authorization_code)
        if value and value["client_id"] == client.client_id:
            return AuthorizationCode(code=authorization_code, **value)
        return None

    async def exchange_authorization_code(self, client, authorization_code):
        with self.db() as conn:
            value = self.read("code", authorization_code.code, consume=True, conn=conn)
            if not value or value["client_id"] != client.client_id:
                raise TokenError("invalid_grant")
            refresh = secrets.token_urlsafe(32)
            subject = secrets.token_urlsafe(24)
            self.put("grant", subject, {"client_id": client.client_id}, REFRESH_TTL, conn)
            self.put("refresh", refresh, self.token_data(client, subject, REFRESH_TTL), REFRESH_TTL, conn)
            self.keep_client(client.client_id, conn)
            return self.issue_access_token(client, subject, refresh, conn)

    def keep_client(self, client_id, conn):
        # The SDK authenticates the client before refresh and revocation, so the
        # registration must outlive the grant it serves.
        conn.execute("UPDATE oauth SET expires = ? WHERE kind = 'client' AND key = ?",
                     (int(time.time()) + REFRESH_TTL, _lookup_key(self.salt, client_id)))

    def token_data(self, client, subject, ttl):
        return {"client_id": client.client_id, "scopes": [SCOPE], "subject": subject,
                "expires_at": int(time.time()) + ttl, "resource": self.resource}

    def issue_access_token(self, client, subject, refresh, conn):
        token = secrets.token_urlsafe(32)
        self.put("token", token, self.token_data(client, subject, ACCESS_TTL), ACCESS_TTL, conn)
        return OAuthToken(access_token=token, expires_in=ACCESS_TTL, refresh_token=refresh, scope=SCOPE)

    async def load_access_token(self, token):
        with self.db() as conn:
            value = self.read("token", token, conn=conn)
            if value and self.read("grant", value["subject"], conn=conn):
                return AccessToken(token=token, **value)
        return None

    async def revoke_token(self, token):
        if token.subject:
            self.read("grant", token.subject, consume=True)

    async def load_refresh_token(self, client, refresh_token):
        with self.db() as conn:
            value = self.read("refresh", refresh_token, conn=conn)
            if (value and value["client_id"] == client.client_id
                    and self.read("grant", value["subject"], conn=conn)):
                return RefreshToken(token=refresh_token, **value)
        return None

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        if set(scopes) != {SCOPE}:
            raise TokenError("invalid_scope")
        with self.db() as conn:
            value = self.read("refresh", refresh_token.token, consume=True, conn=conn)
            if (not value or value["client_id"] != client.client_id
                    or not self.read("grant", value["subject"], conn=conn)):
                raise TokenError("invalid_grant")
            subject = value["subject"]
            self.read("grant", subject, consume=True, conn=conn)
            self.put("grant", subject, {"client_id": client.client_id}, REFRESH_TTL, conn)
            self.put("refresh", refresh_token.token, self.token_data(client, subject, REFRESH_TTL), REFRESH_TTL, conn)
            self.keep_client(client.client_id, conn)
            return self.issue_access_token(client, subject, refresh_token.token, conn)


def server_for(store):
    options = ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE])
    server = FastMCP(
        "Jon Branding Telegram Task", auth_server_provider=store, stateless_http=True,
        streamable_http_path=MCP_PATH, json_response=True,
        auth=AuthSettings(issuer_url=store.origin, resource_server_url=store.resource,
                          client_registration_options=options, revocation_options=RevocationOptions(enabled=True),
                          required_scopes=[SCOPE]),
        transport_security=TransportSecuritySettings(allowed_hosts=[urlsplit(store.origin).netloc],
                                                     allowed_origins=[store.origin, "https://gemini.google.com"]),
        max_request_body_size=48 * 1024,
    )
    register_task_tools(server)

    @server.custom_route(PAIR_PATH, methods=["GET"])
    async def pair(request):
        key = request.query_params.get("request", "")
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        redirect = store.approval_response(key)
        if redirect:
            return RedirectResponse(redirect, status_code=303, headers=headers)
        if store.read("pending", key) is None:
            return PlainTextResponse("Approval request expired", status_code=404, headers=headers)
        return HTMLResponse('<meta http-equiv="refresh" content="10">'
                            '<h1>Jon Branding Telegram Task</h1>'
                            '<p>Waiting for the owner to approve read access to Task 555.</p>'
                            f'<p>Request code: <code>{escape(key)}</code></p>', headers=headers)

    return server


def main():
    import logging

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    store = OAuthStore(os.environ["GEMINI_TASK_DB"], os.environ["GEMINI_TASK_ORIGIN"].rstrip("/"))
    if args.approve:
        import getpass
        if not store.approve(getpass.getpass("Request ID: ").strip()):
            raise SystemExit("No pending approval for this request")
        return
    for logger in ("httpx", "httpx2", "mcp.client.streamable_http"):
        logging.getLogger(logger).setLevel(logging.WARNING)
    uvicorn.run(server_for(store).streamable_http_app(), host="127.0.0.1", port=8797, access_log=False)


if __name__ == "__main__":
    main()
