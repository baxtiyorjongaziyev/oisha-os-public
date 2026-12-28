"""OAuth validation, token hashing, revocation, and approval UI helpers for MCP connectors."""

from __future__ import annotations

import functools
import hashlib
import os
import re
import sqlite3
from html import escape
from typing import Any
from urllib.parse import urlsplit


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


def auth_settings(auth: Any) -> Any:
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


def register_routes(mcp: Any, auth: Any) -> None:
    """Approval page (opened from Telegram) and the waiting page claude.ai shows."""
    from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

    head = _HEAD_TPL.format(escape(auth.service))

    @mcp.custom_route("/oauth/wait", methods=["GET"])
    async def wait(request):
        key = request.query_params.get("request", "")
        target = auth.finish(key)
        if target:
            return RedirectResponse(target, status_code=303, headers=_NO_STORE)
        if auth.read("pending", key) is None:
            return PlainTextResponse("Soʻrov muddati tugagan. Ulagichni qaytadan qoʻshing.",
                                     status_code=404, headers=_NO_STORE)
        return HTMLResponse(head + '<meta http-equiv="refresh" content="4">'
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
            return HTMLResponse(head + f"<h2>{escape(msg)}</h2>", headers=_NO_STORE)
        key = request.query_params.get("a", "")
        ticket = auth.read("approve", key)
        if not ticket:
            return HTMLResponse(head + "<h2>Bu havola eskirgan yoki ishlatilgan.</h2>",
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
            head + body
            + f'<form method="post"><input type="hidden" name="a" value="{escape(key)}">'
            + button.format(v="allow", t="Tasdiqlash") + button.format(v="deny", t="Rad etish")
            + "</form>", headers=_NO_STORE)
