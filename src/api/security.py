"""Central authorization boundary for Oisha's private API surfaces.

Accepted credentials:
- exact ``Bearer OISHA_API_SECRET`` for trusted service-to-service calls;
- an owner/admin JWT signed with a strong ``JWT_SECRET`` (or
  ``OISHA_API_SECRET`` as a temporary non-Telegram fallback);
- an authenticated Nginx Basic Auth identity forwarded from a loopback proxy.

The policy deliberately fails closed when secrets are missing or too short.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from typing import Any

import jwt
from fastapi import Depends, HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

from src.api.auth_service import session_revoked
from src.api.crm_navigation import login_redirect
from src.api.rbac import Principal, Role

logger = logging.getLogger(__name__)

_ALLOWED_SESSION_ROLES = frozenset({Role.OWNER, Role.ADMIN, Role.SELLER, Role.TARGETOLOG, Role.VIEWER})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_MIN_SESSION_SECRET_BYTES = 32
_PROTECTED_PREFIXES = (
    "/api/",
    "/internal/",
    "/mcp",
    "/telegram-mcp",
    "/client",
    "/ws/live",
    # OpenAI-compatible gateway → agent orkestratori (CRM konteksti, LLM xarajati)
    "/v1/",
    # FastAPI schema/UI: lists every private route; was public in prod (2026-11-07).
    "/docs",
    "/redoc",
    "/openapi.json",
    # Cockpit pages; their data routes also check permissions in the router.
    "/cockpit",
    "/oisha-console",
    "/metasell-console",
)
_PUBLIC_PATHS = frozenset(
    {
        "/api/auth/telegram/login",
        "/api/auth/telegram/callback",
        "/api/auth/telegram/poll",
        "/api/auth/telegram/otp",
        "/api/auth/token/login",
        "/api/auth/email/login",
        # Route ichida faqat Telegram orqali kirgan egasi oʻtadi (fail-closed).
        "/api/auth/password/setup",
        "/api/auth/airtable/login",
        "/api/auth/airtable/callback",
        # Personal Google Drive OAuth onboarding (one-time SHA256 ticket + Google CSRF state)
        "/api/integrations/gdrive/connect",
        "/api/integrations/gdrive/callback",
        "/api/integrations/gdrive/complete",
        # Web chat widget guest tokens and messaging
        "/api/chat/token",
        "/api/chat/send",
        # Saytdagi "Sizga qo'ng'iroq qilamiz" vidjeti (rate limit + honeypot route ichida)
        "/api/callback-request",
        # Call tracking: saytdagi JS uchun manba → ochiq telefon raqamlari
        "/api/call-tracking/config",
        # Vidjet JS fayli (prod Nginx faqat /api/* ni backend'ga yuboradi)
        "/api/callback-widget.js",
        # Telefoniya / MacroDroid kiruvchi qo'ng'iroq signallari (route ichida secret tekshiriladi)
        "/api/telephony/incoming-call",
        # Server CAPI intake authenticates its dedicated bearer inside the route.
        "/api/marketing/capi/events",
        # CAPI web console handles auth and browser login redirection in route.
        "/api/marketing/capi/console",
        "/capi",
        # Meta must reach this exact verification/event endpoint. The route
        # validates the verify token (GET) and x-hub-signature-256 (POST).
        "/api/instagram/webhook",
        # WhatsApp Cloud API webhook: same Meta verify-token / signature checks in route.
        "/api/whatsapp/webhook",
        # AmoCRM webhook endpoints
        "/api/amocrm/tasks/webhook",
        "/api/amocrm/webhook",
        "/webhook/amocrm",
        "/webhook/amocrm/tasks",
        "/webhook/amocrm/chats",
        # Smart Attendance ekran qobiqlari (HTML/JS). Ma'lumot endpointlari RBAC bilan himoyalangan.
        "/api/attendance/app",
        "/api/attendance/app/kiosk",
        "/api/attendance/app/admin",
        "/api/attendance/app/common.js",
        "/api/attendance/app/employee.js",
        "/api/attendance/app/admin.js",
        # Oisha Connect sahifasi statik; maʼlumot /api/connect/* da principal bilan himoyalangan.
        "/api/connect/app",
        "/api/connect/app/connect.js",
        # Ofis monitori: kiosk kaliti yoki sessiya route ichida tekshiriladi (fail-closed).
        "/api/attendance/kiosk/qr",
        # Payme Merchant API endpoints (authenticated via Basic Auth in handler)
        "/payme",
        "/api/payme",
        # amoCRM 1:1 (crm.jonbranding.uz / sotuv) ekran va auth yoʻllari
        "/sotuv",
        "/dialer",
        "/crm",
        "/api/crm/dialer/auth/sellers",
        "/api/crm/dialer/auth/login",
        "/api/crm/dialer/auth/login-by-phone",
        "/api/crm/dialer/auth/logout",
        "/api/moizvonki/webhook",
        # Sotuvchi paneli sahifasi statik (login redirect); /data himoyalangan.
        "/api/seller-panel",
    }
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        value = getter()
    return str(value).lstrip("\ufeff").strip()


def _is_strong_session_secret(value: str) -> bool:
    return len(value.encode("utf-8")) >= _MIN_SESSION_SECRET_BYTES


def _auth_setting(name: str) -> str:
    """Auth sozlamasini o'qish — env ustun, keyin settings.

    `settings` jarayon boshida bir marta yuklanadi, shuning uchun keyin
    o'rnatilgan env qiymatini (deploy skriptlari, testlardagi monkeypatch)
    ko'rmaydi. Env'ni birinchi tekshirish shu farqni yopadi va sozlama
    faqat bir joyda e'lon qilingan bo'lib qoladi.
    """
    from src.settings import settings

    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        raw = getattr(settings, name, "")
    return _clean(raw)


def _session_secret() -> str:
    """Use a strong non-Telegram key for browser sessions."""
    candidate = _auth_setting("JWT_SECRET") or _auth_setting("OISHA_API_SECRET")
    if _is_strong_session_secret(candidate):
        return candidate
    if candidate:
        return hashlib.sha256(f"oisha-session-{candidate}".encode()).hexdigest()
    return ""


def authorize_request_values(
    *,
    authorization: str,
    api_secret: str,
    proxy_user: str,
    client_host: str,
    session_token: str,
    jwt_secret: str,
    service_tokens_json: str = "",
    proxy_role_map_json: str = "",
) -> Principal | None:
    """Return a normalized principal when the supplied credentials are trusted."""

    expected_api_secret = _clean(api_secret)
    supplied_authorization = _clean(authorization)
    if expected_api_secret and hmac.compare_digest(
        supplied_authorization, f"Bearer {expected_api_secret}"
    ):
        return Principal(subject="api-secret", role=Role.OWNER, auth_type="bearer")

    bearer_prefix = "Bearer "
    if supplied_authorization.startswith(bearer_prefix):
        supplied_token = supplied_authorization[len(bearer_prefix) :]
        try:
            service_tokens = json.loads(_clean(service_tokens_json) or "{}")
        except (TypeError, ValueError):
            service_tokens = {}
        service = service_tokens.get(supplied_token) if isinstance(service_tokens, dict) else None
        if isinstance(service, dict):
            subject = _clean(service.get("subject"))
            scopes = service.get("scopes")
            if subject and isinstance(scopes, list) and all(
                isinstance(scope, str) and scope.strip() for scope in scopes
            ):
                return Principal(
                    subject=subject,
                    role=Role.SERVICE,
                    auth_type="bearer",
                    scopes=frozenset(scope.strip() for scope in scopes),
                )

    forwarded_user = _clean(proxy_user)
    normalized_host = _clean(client_host).lower()
    if forwarded_user and normalized_host in _LOOPBACK_HOSTS:
        try:
            role_map = json.loads(_clean(proxy_role_map_json) or "{}")
        except (TypeError, ValueError):
            role_map = {}
        mapped_role = role_map.get(forwarded_user) if isinstance(role_map, dict) else None
        try:
            role = Role(_clean(mapped_role).lower())
        except ValueError:
            return None
        if role is Role.SERVICE:
            return None
        return Principal(
            subject=forwarded_user,
            role=role,
            auth_type="trusted_proxy",
        )

    dedicated_jwt_secret = _clean(jwt_secret)
    token = _clean(session_token)
    if not _is_strong_session_secret(dedicated_jwt_secret) or not token:
        return None

    try:
        payload = jwt.decode(token, dedicated_jwt_secret, algorithms=["HS256"])
        if session_revoked(payload):
            return None
    except Exception:
        logger.error("Exception handled in %s", __name__, exc_info=True)
        return None

    role_value = _clean(payload.get("role")).lower()
    subject = _clean(payload.get("sub"))
    try:
        role = Role(role_value)
    except ValueError:
        return None
    if role not in _ALLOWED_SESSION_ROLES or not subject:
        return None

    return Principal(
        subject=subject,
        role=role,
        auth_type="session",
        path_prefix=_clean(payload.get("path_prefix")),
    )


def website_lead_authorized(authorization: str | None) -> bool:
    """Only for the website's POST /api/leads. Never a general service token."""
    secret = os.getenv("OISHA_WEBSITE_LEAD_SECRET", "").strip()
    return (
        len(secret) >= 32
        and isinstance(authorization, str)
        and hmac.compare_digest(authorization.encode(), f"Bearer {secret}".encode())
    )


def authorize_connection(connection: HTTPConnection) -> Principal | None:
    if connection.headers.get("Authorization", "").startswith("Bearer jbweb_"):
        from src.api.website_identity import website_principal

        return website_principal(connection)
    if (
        connection.scope.get("type") == "http"
        and connection.scope.get("method") == "POST"
        and connection.scope.get("path") == "/api/leads"
        and website_lead_authorized(connection.headers.get("Authorization"))
    ):
        return Principal(
            subject="website-leads", role=Role.SERVICE, auth_type="bearer",
            path_prefix="/api/leads",
        )
    client_host = connection.client.host if connection.client else ""
    principal = authorize_request_values(
        authorization=connection.headers.get("Authorization", ""),
        api_secret=_auth_setting("OISHA_API_SECRET"),
        proxy_user=connection.headers.get("X-Oisha-Authenticated-User", ""),
        client_host=client_host,
        session_token=connection.cookies.get("oisha_token", ""),
        jwt_secret=_session_secret(),
        service_tokens_json=_auth_setting("OISHA_SERVICE_TOKENS_JSON"),
        proxy_role_map_json=_auth_setting("OISHA_PROXY_ROLE_MAP_JSON"),
    )
    if principal is not None and principal.path_prefix:
        path = connection.scope.get("path", "")
        prefixes = [p for p in (x.strip() for x in principal.path_prefix.split(",")) if p]
        if not any(path == p or path.startswith(f"{p}/") for p in prefixes):
            return None
    return principal


def require_admin_access(connection: HTTPConnection) -> Principal:
    principal = authorize_connection(connection)
    if principal is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return principal


def is_protected_path(path: str) -> bool:
    normalized = path.rstrip("/") or "/"
    if normalized in _PUBLIC_PATHS:
        return False
    # Dialer API enforces seller-session auth at router level
    # (crm_dialer.require_dialer_access; login routes live in crm_auth_routes).
    # Only the secret-verified Moizvonki webhook is exempt under /api/moizvonki.
    if normalized.startswith("/api/crm/dialer/"):
        return False
    # Oisha Connect MCP: route ichida shaxsiy oc_ kalit (hash) bilan autentifikatsiya.
    if normalized == "/api/connect/mcp" or normalized.startswith("/api/connect/mcp/"):
        return False
    # Shared task registry enforces its own per-bot TASK_REGISTRY_TOKENS bearer guard.
    if normalized == "/api/tasks" or normalized.startswith("/api/tasks/"):
        return False
    # Shared lesson ledger uses the same per-bot TASK_REGISTRY_TOKENS bearer guard.
    if normalized == "/api/lessons" or normalized.startswith("/api/lessons/"):
        return False
    # Observation inbox (Amina/Mr.Jon) uses the same per-bot bearer guard.
    if normalized == "/api/observations" or normalized.startswith("/api/observations/"):
        return False
    if "/telephony/webhook" in normalized:
        return False
    if normalized == "/api/moizvonki/webhook":
        return False
    return any(
        normalized == prefix.rstrip("/") or normalized.startswith(prefix)
        for prefix in _PROTECTED_PREFIXES
    )


def _secure_session_cookie_headers(headers):
    secured = []
    allow_insecure = os.getenv("ALLOW_INSECURE_COOKIES", "").strip() in ("1", "true", "yes")
    for name, value in headers:
        if name.lower() == b"set-cookie" and value.lower().startswith(b"oisha_token="):
            lower_value = value.lower()
            if not allow_insecure and b"; secure" not in lower_value:
                value += b"; Secure"
            if b"; httponly" not in lower_value:
                value += b"; HttpOnly"
        secured.append((name, value))
    return secured


class ApiAccessMiddleware:
    """ASGI middleware protecting HTTP, SSE and WebSocket private surfaces."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        async def secure_send(message):
            if message.get("type") == "http.response.start":
                message = dict(message)
                message["headers"] = _secure_session_cookie_headers(
                    list(message.get("headers", []))
                )
            await send(message)

        downstream_send = secure_send if scope_type == "http" else send

        if scope_type == "http" and scope.get("method") == "OPTIONS":
            await self.app(scope, receive, downstream_send)
            return

        path = scope.get("path", "")
        if not is_protected_path(path):
            await self.app(scope, receive, downstream_send)
            return

        connection = HTTPConnection(scope)
        if authorize_connection(connection) is not None:
            await self.app(scope, receive, downstream_send)
            return

        if scope_type == "websocket":
            await send({"type": "websocket.close", "code": 4401, "reason": "Unauthorized"})
            return

        response = login_redirect(connection) or JSONResponse({"detail": "Unauthorized"}, status_code=401)
        await response(scope, receive, downstream_send)


AdminAccess = Depends(require_admin_access)
