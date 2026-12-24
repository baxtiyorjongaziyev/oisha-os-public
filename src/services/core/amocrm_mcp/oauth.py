"""OAuth for the amoCRM MCP, approved by the owner in Telegram.

claude.ai adds the connector with the plain URL (no secret in it). When it
asks for access, Oisha sends the owner a Telegram message with a one-time
link; the owner opens it and presses "Tasdiqlash". Only then does claude.ai
get a token. Tokens are stored hashed and can be revoked with
``scripts/run_amocrm_mcp.py --revoke-all``.

One approval is meant to last: the grant and its refresh tokens slide forward
on every refresh, so a connector in use never expires. A rotated refresh
token stays valid until the client shows it holds a newer one, so two
refreshes at once, or a reply lost in a restart, no longer disconnect it.

The old static secret (``AMOCRM_MCP_TOKEN``) keeps working as a bearer token
and in the ``/k/<secret>/mcp`` path, so existing clients do not break.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from html import escape
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizeError, RefreshToken, RegistrationError, TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from src.services.core.amocrm_mcp.clients import callback_platform, valid_callback
from src.services.core.amocrm_mcp.oauth_http import BearerAuth, SecretPath  # noqa: F401

SCOPE = "amocrm"
ACCESS_TTL = 86400
REFRESH_TTL = 365 * 86400  # sliding: renewed on every refresh
REFRESH_KEEP = 4           # refresh tokens of one grant that stay valid at once
CLIENT_TTL = 86400
PENDING_TTL = 10 * 60
MAX_PENDING = 5


def portable_callbacks(value: str, *, allow_empty: bool = False) -> frozenset[str]:
    """Require operator-verified, exact callbacks; never accept host wildcards."""
    callbacks = frozenset(part.strip() for part in value.split(",") if part.strip())
    if not callbacks and not allow_empty:
        raise ValueError("At least one exact OAuth callback is required")
    for callback in callbacks:
        uri = urlsplit(callback)
        loopback = uri.scheme == "http" and uri.hostname in {"127.0.0.1", "::1"}
        if (not (uri.scheme == "https" or loopback) or not uri.hostname
                or not uri.path.startswith("/") or uri.username is not None
                or uri.password is not None or uri.fragment or "*" in callback
                or any(ch.isspace() for ch in callback)):
            raise ValueError("OAuth callbacks must be exact HTTPS or loopback URLs")
        # Validation also rejects malformed ports.
        port = uri.port
        if loopback and port is None:
            raise ValueError("Loopback OAuth callbacks require an explicit port")
    return callbacks


def codex_loopback_ports(value: str) -> frozenset[int]:
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if any(not re.fullmatch(r"[0-9]{1,5}", part) or not 1024 <= int(part) <= 65535 for part in parts):
        raise ValueError("Codex loopback ports must be explicitly set (1024–65535)")
    return frozenset(map(int, parts))


STATIC_CLIENT = "static-secret"
AMOCRM_CONSENT = "Tasdiqlasangiz, u bitimlarni koʻradi va oʻzgartira oladi (oʻchira olmaydi)."
def revoke_all_grants(path: str) -> int:
    """Delete stored authorizations without validating unrelated server config."""
    conn = sqlite3.connect(path, timeout=30)
    try:
        with conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth'"
            ).fetchone()
            if not exists:
                return 0
            return conn.execute(
                "DELETE FROM oauth WHERE kind IN "
                "('grant','refresh','token','code','approved','pending','approve',"
                "'crm-ticket','crm-approved')"
            ).rowcount
    finally:
        conn.close()


@functools.lru_cache(maxsize=2048)
def _key(salt: bytes, value: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", value.encode(), salt, 200000).hex()


def send_telegram(text: str, button_text: str, url: str) -> bool:
    """Send the owner a message with one URL button (BOT_TOKEN / OWNER_ID from .env)."""
    import requests

    token, chat_id = os.environ.get("BOT_TOKEN"), os.environ.get("OWNER_ID")
    if not token or not chat_id:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True,
                  "reply_markup": {"inline_keyboard": [[{"text": button_text, "url": url}]]}},
            timeout=10,
        )
        return resp.status_code == 200
    except Exception:  # the exception text can contain the bot token
        return False


class OwnerApprovedOAuth:
    """OAuth provider for FastMCP: dynamic registration, owner approval, PKCE."""

    def __init__(self, path: str, base_url: str, static_secret: str = "",
                 notify: Callable[[str, str, str], bool] = send_telegram, *,
                 scope: str = SCOPE, service: str = "amoCRM",
                 consent: str = AMOCRM_CONSENT,
                 callbacks: Optional[frozenset[str]] = None,
                 loopback_ports: frozenset[int] = frozenset()) -> None:
        self.path = path
        self.loopback_ports = codex_loopback_ports(",".join(map(str, loopback_ports)))
        self._default_callbacks = callbacks is None
        self.callbacks = (frozenset() if callbacks is None
                          else portable_callbacks(",".join(callbacks),
                                                  allow_empty=bool(self.loopback_ports)))
        self.extra_origins = sorted({f"{uri.scheme}://{uri.netloc}"
                                     for uri in map(urlsplit, self.callbacks)})
        self.scope = scope                       # OAuth scope (one per connector)
        self.service = service                   # shown in Telegram and on the pages
        self.consent = consent                   # what approving gives, plain text
        self.base = base_url.rstrip("/")          # e.g. https://oisha.jonbranding.uz/amocrm
        self.resource = self.base + "/mcp"
        self._static = static_secret.encode()
        self._notify = notify
        with self.db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS oauth (kind TEXT, key TEXT, value TEXT, "
                         "expires INTEGER, PRIMARY KEY (kind, key))")
            conn.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value BLOB)")
            conn.execute("INSERT OR IGNORE INTO meta VALUES ('salt', ?)", (secrets.token_bytes(16),))
            self.salt = bytes(conn.execute("SELECT value FROM meta WHERE name='salt'").fetchone()[0])

    # ---- storage ------------------------------------------------------------
    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def put(self, kind: str, key: str, value: Any, ttl: int, conn=None) -> None:
        if conn is None:
            with self.db() as c:
                return self.put(kind, key, value, ttl, c)
        now = int(time.time())
        conn.execute("DELETE FROM oauth WHERE expires <= ?", (now,))
        conn.execute("INSERT OR REPLACE INTO oauth VALUES (?, ?, ?, ?)",
                     (kind, _key(self.salt, key), json.dumps(value), now + ttl))

    def read(self, kind: str, key: str, *, consume: bool = False, conn=None) -> Any:
        if conn is None:
            with self.db() as c:
                return self.read(kind, key, consume=consume, conn=c)
        args = (kind, _key(self.salt, key), int(time.time()))
        sql = ("DELETE FROM oauth WHERE kind=? AND key=? AND expires>? RETURNING value" if consume
               else "SELECT value FROM oauth WHERE kind=? AND key=? AND expires>?")
        row = conn.execute(sql, args).fetchone()
        return json.loads(row[0]) if row else None

    def revoke_all(self) -> int:
        return revoke_all_grants(self.path)

    # ---- clients --------------------------------------------------------------
    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        value = self.read("client", client_id)
        return OAuthClientInformationFull.model_validate(value) if value else None

    def _callback_allowed(self, value: str) -> bool:
        if self._default_callbacks and valid_callback(value):
            return True
        if value in self.callbacks:
            return True
        if not self.loopback_ports:
            return False
        uri = urlsplit(value)
        # Current Codex adds a nonce segment even with a fixed callback base.
        # Admit only the exact base/port + one nonce at registration; the full
        # URI registered by that client is still required at authorization.
        return bool(uri.scheme == "http" and
                    uri.netloc in {f"127.0.0.1:{port}" for port in self.loopback_ports} and
                    re.fullmatch(r"/oauth/callback/[A-Za-z0-9_-]{8,64}", uri.path) and
                    not uri.query and not uri.fragment and not any(ch.isspace() for ch in value))

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or any(not self._callback_allowed(u) for u in uris):
            raise RegistrationError("invalid_redirect_uri", "OAuth redirect URI is not registered")
        scope_parts = (client_info.scope or self.scope).split()
        for needed in (self.scope, "offline_access"):
            if needed not in scope_parts:
                scope_parts.append(needed)
        stored = client_info.model_copy(update={"scope": " ".join(scope_parts)})
        self.put("client", client_info.client_id, stored.model_dump(mode="json"), CLIENT_TTL)

    # ---- authorization ----------------------------------------------------------
    async def authorize(self, client: OAuthClientInformationFull, params: Any) -> str:
        callback = str(params.redirect_uri)
        platform = callback_platform(callback)
        client_uris = {str(u) for u in client.redirect_uris or []}
        if (not self._callback_allowed(callback)
                or not client_uris or callback not in client_uris
                or params.resource not in (None, self.resource)):
            raise AuthorizeError("invalid_request", "Invalid callback or resource")
        with self.db() as conn:
            pending = conn.execute("SELECT COUNT(*) FROM oauth WHERE kind='pending' AND expires>?",
                                   (int(time.time()),)).fetchone()[0]
        if pending >= MAX_PENDING:
            raise AuthorizeError("temporarily_unavailable", "Too many pending requests")
        request_key, approve_key = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        data = {"client_id": client.client_id, "client_name": client.client_name or "",
                "platform": platform, **params.model_dump(mode="json")}
        self.put("pending", request_key, data, PENDING_TTL)
        callback_host = urlsplit(callback).netloc
        self.put("approve", approve_key, {"request": request_key, "platform": platform,
                                          "callback_host": callback_host,
                                          "client_name": client.client_name or ""}, PENDING_TTL)
        if platform:
            text = (f"{platform} {self.service} ulagichiga kirish soʻrayapti"
                    f"{' (' + client.client_name + ')' if client.client_name else ''}. "
                    f"Agar hozir {platform} da ulagichni oʻzingiz qoʻshayotgan boʻlsangiz, tasdiqlang. "
                    "Havola 10 daqiqa amal qiladi.")
        else:
            text = (f"{self.service} ulagichiga {callback_host} orqali kirish soʻraldi. "
                    "Agar shu ulanishni hozir oʻzingiz boshlagan boʻlsangiz, tasdiqlang. "
                    "Havola 10 daqiqa amal qiladi.")
        if not self._notify(text, "Koʻrish va tasdiqlash", f"{self.base}/oauth/approve?a={approve_key}"):
            raise AuthorizeError("server_error", "Owner could not be notified")
        return f"{self.base}/oauth/wait?{urlencode({'request': request_key})}"

    def decide(self, approve_key: str, allow: bool) -> bool:
        with self.db() as conn:
            ticket = self.read("approve", approve_key, consume=True, conn=conn)
            if not ticket:
                return False
            pending = self.read("pending", ticket["request"], consume=True, conn=conn)
            if not pending:
                return False
            self.put("approved" if allow else "denied", ticket["request"], pending, 180, conn)
            return True

    def finish(self, request_key: str) -> Optional[str]:
        """Redirect URL for claude.ai once the owner decided, else None."""
        with self.db() as conn:
            done = self.read("approved", request_key, consume=True, conn=conn)
            error = None
            if done is None:
                done = self.read("denied", request_key, consume=True, conn=conn)
                if done is None:
                    return None
                error = "access_denied"
            query = []
            if error is None:
                code = secrets.token_urlsafe(32)
                self.put("code", code, {
                    "scopes": self._granted_scopes(done.get("scopes")), "expires_at": time.time() + 60,
                    "client_id": done["client_id"], "redirect_uri": done["redirect_uri"],
                    "redirect_uri_provided_explicitly": done["redirect_uri_provided_explicitly"],
                    "code_challenge": done["code_challenge"], "resource": self.resource,
                }, 60, conn)
                query.append(("code", code))
            else:
                query.append(("error", error))
        uri = urlsplit(done["redirect_uri"])
        query = parse_qsl(uri.query, keep_blank_values=True) + query
        if done.get("state") is not None:
            query.append(("state", done["state"]))
        return urlunsplit(uri._replace(query=urlencode(query)))

    # ---- tokens -------------------------------------------------------------
    async def load_authorization_code(self, client, code: str) -> Optional[AuthorizationCode]:
        value = self.read("code", code)
        if value and value["client_id"] == client.client_id:
            return AuthorizationCode(code=code, **value)
        return None

    def _refresh_scopes(self) -> list[str]:
        return [self.scope, "offline_access"]

    def _granted_scopes(self, raw_scopes: Any) -> list[str]:
        scopes = [self.scope]
        if "offline_access" in (raw_scopes or ()):
            scopes.append("offline_access")
        return scopes

    def _token_data(self, client_id: str, subject: str, ttl: int,
                    scopes: Optional[list[str]] = None) -> Dict[str, Any]:
        return {"client_id": client_id, "scopes": self._granted_scopes(scopes), "subject": subject,
                "expires_at": int(time.time()) + ttl, "resource": self.resource}

    def _issue(self, client_id: str, subject: str, refresh: str, conn,
               scopes: Optional[list[str]] = None) -> OAuthToken:
        token = secrets.token_urlsafe(32)
        self.put("token", token, self._token_data(client_id, subject, ACCESS_TTL), ACCESS_TTL, conn)
        return OAuthToken(access_token=token, expires_in=ACCESS_TTL, refresh_token=refresh,
                          scope=" ".join(self._granted_scopes(scopes)))

    def _keep_client(self, client_id: str, conn) -> None:
        conn.execute("UPDATE oauth SET expires=? WHERE kind='client' AND key=?",
                     (int(time.time()) + REFRESH_TTL, _key(self.salt, client_id)))

    async def exchange_authorization_code(self, client, code: AuthorizationCode) -> OAuthToken:
        with self.db() as conn:
            value = self.read("code", code.code, consume=True, conn=conn)
            if not value or value["client_id"] != client.client_id:
                raise TokenError("invalid_grant")
            granted = self._granted_scopes(value.get("scopes"))
            refresh, subject = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
            self.put("grant", subject, {"client_id": client.client_id,
                                        "chain": [_key(self.salt, refresh)]}, REFRESH_TTL, conn)
            self.put("refresh", refresh, self._token_data(client.client_id, subject, REFRESH_TTL,
                                                          self._refresh_scopes()), REFRESH_TTL, conn)
            self._keep_client(client.client_id, conn)
            return self._issue(client.client_id, subject, refresh, conn, granted)

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        if self._static and hmac.compare_digest(token.encode(), self._static):
            return AccessToken(token=token, client_id=STATIC_CLIENT, scopes=[self.scope],
                               expires_at=None, resource=self.resource)
        with self.db() as conn:
            value = self.read("token", token, conn=conn)
            if value and self.read("grant", value["subject"], conn=conn):
                return AccessToken(token=token, **value)
        return None

    async def revoke_token(self, token: Any) -> None:
        if getattr(token, "subject", None):
            self.read("grant", token.subject, consume=True)

    async def load_refresh_token(self, client, refresh_token: str) -> Optional[RefreshToken]:
        with self.db() as conn:
            value = self.read("refresh", refresh_token, conn=conn)
            if (value and value["client_id"] == client.client_id
                    and self.read("grant", value["subject"], conn=conn)):
                # Any subset of these may be asked for on refresh (MCP SDK check).
                return RefreshToken(token=refresh_token, **{**value, "scopes": self._refresh_scopes()})
        return None

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes) -> OAuthToken:
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")  # hold the write lock so --revoke-all cannot interleave
            value = self.read("refresh", refresh_token.token, conn=conn)
            grant = value and self.read("grant", value["subject"], conn=conn)
            presented = _key(self.salt, refresh_token.token)
            chain = (grant or {}).get("chain") or [presented]  # grants made before chains
            if not value or value["client_id"] != client.client_id or not grant or presented not in chain:
                raise TokenError("invalid_grant")
            subject, new_refresh = value["subject"], secrets.token_urlsafe(32)
            # The client holds the presented token, so older ones are done; newer ones
            # (answers to parallel refreshes it may still be holding) stay valid.
            older, newer = chain[:chain.index(presented)], chain[chain.index(presented) + 1:]
            keep_newer = newer[max(0, len(newer) - (REFRESH_KEEP - 2)):]
            dropped = older + newer[:len(newer) - len(keep_newer)]
            conn.executemany("DELETE FROM oauth WHERE kind='refresh' AND key=?", [(k,) for k in dropped])
            self.put("refresh", new_refresh, self._token_data(client.client_id, subject, REFRESH_TTL,
                                                              self._refresh_scopes()), REFRESH_TTL, conn)
            chain = [presented, *keep_newer, _key(self.salt, new_refresh)]
            self.put("grant", subject, {**grant, "chain": chain}, REFRESH_TTL, conn)
            self.put("refresh", refresh_token.token,
                     {**value, "expires_at": int(time.time()) + REFRESH_TTL}, REFRESH_TTL, conn)
            self._keep_client(client.client_id, conn)
            return self._issue(client.client_id, subject, new_refresh, conn,
                               list(scopes or ()) + ["offline_access"])

def auth_settings(auth: OwnerApprovedOAuth) -> Any:
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions

    return AuthSettings(
        issuer_url=auth.base, resource_server_url=auth.resource, required_scopes=[auth.scope],
        validate_token_resource=True,
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[auth.scope, "offline_access"], default_scopes=[auth.scope]),
        revocation_options=RevocationOptions(enabled=True),
    )


_HEAD_TPL = ('<!doctype html><meta charset="utf-8"><meta name="viewport" '
             'content="width=device-width,initial-scale=1"><title>Oisha {}</title>'
             '<body style="font-family:system-ui;max-width:28rem;margin:3rem auto;padding:0 1rem">')
_HEAD = _HEAD_TPL.format("amoCRM")
_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
             "X-Frame-Options": "DENY"}


def register_routes(mcp: Any, auth: OwnerApprovedOAuth) -> None:
    """Approval page (opened from Telegram) and the waiting page claude.ai shows."""
    from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

    _HEAD = _HEAD_TPL.format(escape(auth.service))

    @mcp.custom_route("/oauth/wait", methods=["GET"])
    async def wait(request):
        key = request.query_params.get("request", "")
        target = auth.finish(key)
        if target:
            return RedirectResponse(target, status_code=303, headers=_NO_STORE)
        if auth.read("pending", key) is None:
            return PlainTextResponse("Soʻrov muddati tugagan. Ulagichni qaytadan qoʻshing.",
                                     status_code=404, headers=_NO_STORE)
        return HTMLResponse(_HEAD + '<meta http-equiv="refresh" content="4">'
                            "<h2>Telegramʼda tasdiqlang</h2><p>Oisha sizga Telegramʼda xabar "
                            "yubordi. Undagi tugmani bosib, kirishni tasdiqlang. Bu sahifa "
                            "oʻzi yangilanadi.</p>", headers=_NO_STORE)

    @mcp.custom_route("/oauth/approve", methods=["GET", "POST"])
    async def approve(request):
        if request.method == "POST":
            form = await request.form()
            ok = auth.decide(str(form.get("a", "")), form.get("decision") == "allow")
            msg = ("Tayyor. Ulagichni ochgan ilovaga qayting." if ok
                   else "Bu havola eskirgan yoki ishlatilgan.")
            return HTMLResponse(_HEAD + f"<h2>{escape(msg)}</h2>", headers=_NO_STORE)
        key = request.query_params.get("a", "")
        ticket = auth.read("approve", key)
        if not ticket:
            return HTMLResponse(_HEAD + "<h2>Bu havola eskirgan yoki ishlatilgan.</h2>",
                                status_code=404, headers=_NO_STORE)
        platform = ticket.get("platform")
        button = ('<button name="decision" value="{v}" style="font-size:1.1rem;padding:.7rem '
                  '1.2rem;margin:.3rem">{t}</button>')
        if platform:
            who = escape(ticket.get("client_name") or platform)
            label = who if who == platform else f"{who} ({escape(platform)})"
            body = (
                f"<h2>{label} {escape(auth.service)}ʼga toʻliq kirish soʻrayapti</h2>"
                f"<p>{escape(auth.consent)} "
                f"Faqat hozir {escape(platform)} da ulagichni oʻzingiz qoʻshayotgan boʻlsangiz tasdiqlang.</p>"
            )
        else:
            who = escape(ticket.get("client_name") or "MCP mijoz")
            body = (
                f"<h2>{who} {escape(auth.service)}ʼga kirish soʻrayapti</h2>"
                f"<p>Qaytish manzili: {escape(ticket.get('callback_host') or '')}</p>"
                f"<p>{escape(auth.consent)} "
                "Faqat hozir shu ulanishni oʻzingiz boshlagan boʻlsangiz tasdiqlang.</p>"
            )
        return HTMLResponse(
            _HEAD + body
            + f'<form method="post"><input type="hidden" name="a" value="{escape(key)}">'
            + button.format(v="allow", t="Tasdiqlash") + button.format(v="deny", t="Rad etish")
            + "</form>", headers=_NO_STORE)
