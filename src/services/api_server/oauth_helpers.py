"""Session store, redirect whitelist, and browser session reuse helpers for OAuth routes."""
from __future__ import annotations

import time
from typing import Dict, Optional

from fastapi import Request

from src.api.crm.navigation import CRM_PAGES, WEB_PAGES


class _OAuthSessionStore:
    def __init__(self) -> None:
        self._data: Dict[str, tuple[str, float]] = {}

    async def set(self, key: str, value: str, ttl: int = 600) -> None:
        self._data[key] = (value, time.time() + ttl)

    async def get(self, key: str) -> Optional[str]:
        item = self._data.get(key)
        if not item:
            return None
        val, expires = item
        if time.time() > expires:
            self._data.pop(key, None)
            return None
        return val

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)


_AIRTABLE_SUCCESS_HTML = """
    <html>
        <head>
            <title>Airtable Muvaffaqiyatli Ulandi</title>
            <style>
                body { font-family: 'Inter', sans-serif; text-align: center; padding-top: 50px; background: #f3f4f6; color: #1f2937; }
                .card { background: white; padding: 40px; border-radius: 12px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); display: inline-block; }
                h1 { color: #10b981; }
            </style>
        </head>
        <body>
            <div class="card">
                <h1>✅ Muvaffaqiyatli!</h1>
                <p>Oisha-OS Airtable bilan toʻgʻridan-toʻgʻri bogʻlandi.</p>
                <p>Ushbu oynani yopishingiz mumkin.</p>
            </div>
        </body>
    </html>
    """

_ALLOWED_LOGIN_REDIRECTS: frozenset[str] = frozenset({
    "/",
    "/capi",
    "/api/marketing/capi/console",
})

_ALLOWED_REDIRECTS = {
    **CRM_PAGES,
    **{page: page for page in WEB_PAGES},
    "/capi": "/capi",
    "/api/marketing/capi/console": "/api/marketing/capi/console",
    "/api/attendance/app": "/api/attendance/app",
    "/api/attendance/app/admin": "/api/attendance/app/admin",
    "/api/connect/app": "/api/connect/app",
    "/api/seller-panel/": "/api/seller-panel/",
    # Egasi parolni faqat Telegram bilan kirgach oʻrnatadi.
    "/api/auth/password/setup": "/api/auth/password/setup",
}

# Bu sahifalar Telegram hisobiga bogʻlangan: "Telegram bilan kirish" har doim yangi kirish ochadi,
# aks holda parol yoki kalit bilan kirgan odam sahifaga qaytarilib, hisobini almashtira olmaydi.
_ALWAYS_FRESH_LOGIN = frozenset({
    "/api/auth/password/setup",
    "/api/attendance/app",
    "/api/attendance/app/admin",
    "/api/connect/app",
})


def _safe_redirect_target(target: Optional[str]) -> str:
    """Return a strictly whitelisted relative redirection path with zero untrusted taint."""
    if not target or not isinstance(target, str):
        return "/"
    return _ALLOWED_REDIRECTS.get(target.strip(), "/")


def _safe_login_next(target: Optional[str]) -> str:
    """Return a strictly whitelisted next parameter or empty string."""
    if not target or not isinstance(target, str):
        return ""
    return _ALLOWED_REDIRECTS.get(target.strip(), "")


def _reusable_browser_session(request: Request, target: str) -> bool:
    """Reuse only a valid existing session, never extend its original lifetime."""
    from src.api import auth_service
    from src.api.security import _auth_setting

    # Proxy or bearer identity wins over the cookie on the target page; if it is rejected
    # there, reusing the cookie here would bounce the browser between the two forever.
    if request.headers.get("authorization") or request.headers.get("x-oisha-authenticated-user"):
        return False
    token = request.cookies.get("oisha_token", "")
    secret = _auth_setting("JWT_SECRET")
    if not token or len(secret.encode("utf-8")) < 32:
        return False
    payload = auth_service.decode_session_jwt(token, secret)
    if not payload or not str(payload.get("sub") or "").strip():
        return False
    role = payload.get("role")
    if not isinstance(role, str) or role not in auth_service.SUPPORTED_BROWSER_ROLES:
        return False
    issued, expires = payload.get("iat"), payload.get("exp")
    if type(issued) is not int or type(expires) is not int:
        return False
    now = int(time.time())
    if not issued <= now < expires or expires - issued > auth_service.session_ttl(
        payload["sub"], role, payload.get("amr")
    ):
        return False
    # A seller's existing JWT scope must not be widened during redirection.
    scope = payload.get("path_prefix", "")
    if not isinstance(scope, str):
        return False
    if role == "seller" and target == "/":
        target = "/api/seller-panel/"
    if scope and not any(
        target == prefix or target.startswith(prefix + "/")
        for prefix in (item.strip() for item in scope.split(",")) if prefix
    ):
        return False
    return True
