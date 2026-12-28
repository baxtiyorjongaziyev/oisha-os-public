import base64
import hashlib
import hmac
import logging
import os
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from src.api.rbac import Permission, require_permissions
from src.database import get_db
from src.services.api_server.oauth_helpers import (  # noqa: F401
    _AIRTABLE_SUCCESS_HTML,
    _ALLOWED_LOGIN_REDIRECTS,
    _ALLOWED_REDIRECTS,
    _ALWAYS_FRESH_LOGIN,
    _OAuthSessionStore,
    _reusable_browser_session,
    _safe_login_next,
    _safe_redirect_target,
)
from src.services.core.airtable_client import AirtableClient
from src.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["oauth"])

_oauth_sessions = _OAuthSessionStore()

from src.services.api_server.telegram_extension import (  # noqa: E402, F401
    router as telegram_extension_router,
    telegram_extension_history,
    telegram_extension_send,
)
router.include_router(telegram_extension_router)

from src.services.api_server.password_auth import router as password_auth_router  # noqa: E402
from src.services.api_server.signout import router as signout_router  # noqa: E402

router.include_router(password_auth_router)
router.include_router(signout_router)

# =====================================================================
# Airtable OAuth 2.0 Integratsiyasi
# =====================================================================


@router.get("/api/auth/airtable/login")
async def airtable_login():
    """Redirect to Airtable for OAuth authorization."""
    code_verifier = base64.urlsafe_b64encode(os.urandom(32)).decode("utf-8").rstrip("=")
    code_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(code_verifier.encode("utf-8")).digest()
    ).decode("utf-8").rstrip("=")

    state = base64.urlsafe_b64encode(os.urandom(16)).decode("utf-8").rstrip("=")

    await _oauth_sessions.set(state, code_verifier, ttl=600)

    client = AirtableClient()
    url = client.get_authorization_url(state, code_challenge)
    return RedirectResponse(url)


@router.get("/api/auth/airtable/callback")
async def airtable_callback(code: str = None, state: str = None, error: str = None, error_description: str = None):
    """Handle Airtable OAuth callback."""
    if error:
        raise HTTPException(status_code=400, detail=f"Airtable Auth Error: {error} - {error_description}")

    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing code or state")

    code_verifier = await _oauth_sessions.get(state)
    if code_verifier:
        await _oauth_sessions.delete(state)
    if not code_verifier:
        raise HTTPException(status_code=400, detail="Invalid or expired state")

    client = AirtableClient()
    try:
        await client.exchange_code_for_token(code, code_verifier)
    except Exception as e:
        logger.error(f"Failed to exchange Airtable token: {e}")
        raise HTTPException(status_code=500, detail="Failed to exchange token")

    return HTMLResponse(content=_AIRTABLE_SUCCESS_HTML)


@router.get("/api/auth/airtable/status", dependencies=[require_permissions(Permission.SYSTEM_READ)])
async def airtable_status():
    """Check if Airtable is connected."""
    db = get_db()
    tokens = await db.oauth.get_tokens("airtable")
    if tokens:
        return {"status": "connected", "expires_at": tokens.get("expires_at")}
    return {"status": "disconnected"}


# =====================================================================
# Telegram OAuth Integratsiyasi (ERP Login)
# =====================================================================


@router.get("/api/auth/telegram/login")
async def telegram_login(request: Request, next: Optional[str] = None, reauth: bool = False):
    """Resume a valid session; request fresh authentication when necessary."""
    from src.services.api_server.telegram_seamless_auth import render_telegram_login_response

    target = _safe_redirect_target(next)
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    if not reauth and target not in _ALWAYS_FRESH_LOGIN and _reusable_browser_session(request, target):
        return RedirectResponse(url=target, status_code=303, headers=headers)
    response = render_telegram_login_response(next=next)
    response.headers.update(headers)
    return response


@router.get("/api/auth/telegram/poll")
async def telegram_poll(state: str, next: Optional[str] = None):
    """Poll deep-link authorization state and issue JWT session cookie on approval."""
    from src.services.api_server.telegram_seamless_auth import handle_telegram_poll

    return handle_telegram_poll(state=state, next=next)


@router.post("/api/auth/telegram/otp")
async def telegram_otp(otp: str = Form(...), next: Optional[str] = Form(None)):
    """Authenticate via 6-digit Telegram OTP code."""
    from src.services.api_server.telegram_seamless_auth import handle_telegram_otp

    return handle_telegram_otp(otp=otp, next=next)


@router.post("/api/auth/token/login")
async def token_login(token: str = Form(...), next: Optional[str] = Form(None)):
    """Direct token/key authentication (fallback for IP access or direct targetolog login)."""
    import json
    from src.api import auth_service
    from src.api.security import _auth_setting, _clean, _session_secret

    raw_token = _clean(token)
    api_secret = _auth_setting("OISHA_API_SECRET")
    jwt_secret = _session_secret()
    role, subject = None, None

    if api_secret and hmac.compare_digest(raw_token, api_secret):
        role, subject = "owner", "owner-token"
    else:
        try:
            svc_tokens = json.loads(_auth_setting("SERVICE_TOKENS_JSON") or "{}")
        except Exception:
            svc_tokens = {}
        if isinstance(svc_tokens, dict) and raw_token in svc_tokens:
            role = "targetolog"
            subject = svc_tokens[raw_token].get("subject", "targetolog")

    if not role or not jwt_secret:
        raise HTTPException(status_code=401, detail="Notoʻgʻri kalit yoki token kiritildi")

    session_jwt = auth_service.issue_session_jwt(
        user_id=1,
        username=subject,
        first_name=subject,
        role=role,
        secret=jwt_secret,
        ttl_seconds=auth_service.SESSION_TTL_SECONDS,
    )
    target = _safe_redirect_target(next)
    response = RedirectResponse(url=target, status_code=303)
    response.set_cookie(
        key="oisha_token",
        value=session_jwt,
        max_age=auth_service.SESSION_TTL_SECONDS,
        httponly=True,
        secure=False,
        samesite="lax",
        path="/",
    )
    return response


async def _is_known_telegram_user(user_id: int, role: Optional[str]) -> bool:
    """Owner bergan rol, WHITELIST_IDS yoki faol xodim. Boshqalarga sessiya yoʻq."""
    from src.api import auth_service

    if str(role or "").strip().lower() in auth_service.SUPPORTED_BROWSER_ROLES:
        return True
    if str(user_id) in {str(item) for item in (settings.WHITELIST_IDS or [])}:
        return True
    try:
        from src.database_pool import db_pool
        from src.services.core.attendance import repo

        return await repo.employee_by_telegram(db_pool, str(user_id)) is not None
    except Exception:
        logger.exception("[OAUTH] Xodim roʻyxatini tekshirib boʻlmadi, kirish rad etildi")
        return False


@router.get("/api/auth/telegram/callback")
async def telegram_callback(
    id: int,
    first_name: str,
    hash: str,
    last_name: str = None,
    username: str = None,
    photo_url: str = None,
    auth_date: int = None,
    next: str = None,
):
    """Handle Telegram OAuth callback."""
    from src.api import auth_service
    from src.services.core.crm.seller_field import is_mapped_seller

    bot_token = settings.BOT_TOKEN.get_secret_value()
    fields = {
        "id": str(id) if id is not None else None,
        "first_name": first_name,
        "auth_date": str(auth_date) if auth_date is not None else None,
        "last_name": last_name,
        "username": username,
        "photo_url": photo_url,
    }
    if not auth_service.verify_telegram_hash(fields, bot_token, hash):
        raise HTTPException(status_code=403, detail="Invalid Telegram Auth Hash")

    if not auth_service.is_auth_date_fresh(auth_date):
        raise HTTPException(status_code=403, detail="Auth date is expired")

    db = get_db()
    user = await db.users.get_user(id)
    role = user.get("role", "client") if user else "client"
    if str(id) == str(settings.OWNER_ID):
        role = "owner"
    elif role not in {"owner", "admin"} and is_mapped_seller(id):
        role = "seller"
    elif role == "seller":
        role = "client"  # bazadagi eski rol jamoa roʼyxatini chetlab oʼtmasin

    raw_secret = os.environ.get("JWT_SECRET") or getattr(settings, "JWT_SECRET", "")
    jwt_secret = str(
        getattr(raw_secret, "get_secret_value", lambda: raw_secret)()
        if hasattr(raw_secret, "get_secret_value")
        else raw_secret or ""
    ).strip()
    if not jwt_secret or len(jwt_secret.encode("utf-8")) < 32:
        logger.error("[OAUTH] JWT_SECRET is not configured or shorter than 32 bytes")
        raise HTTPException(
            status_code=503,
            detail="Session signing secret (JWT_SECRET) is not configured or too short (min 32 bytes)",
        )

    if not await _is_known_telegram_user(id, role):
        logger.warning("[OAUTH] Notanish Telegram foydalanuvchi rad etildi: user_id=%s", id)
        raise HTTPException(
            status_code=403,
            detail="Siz Oisha-OS xodimlari roʻyxatida yoʻqsiz. Yangi xodim boʻlsangiz, botga /ulanish Ism Familiya deb yozing.",
        )

    await db.users.upsert_user(
        user_id=id,
        username=username,
        first_name=first_name,
        last_name=last_name
    )

    ttl = auth_service.session_ttl(id, role)
    token = auth_service.issue_session_jwt(
        user_id=id,
        username=username,
        first_name=first_name,
        role=role,
        secret=jwt_secret,
        ttl_seconds=ttl,
    )

    target = _safe_redirect_target(next)
    response = RedirectResponse(url=target)
    response.set_cookie(
        key="oisha_token",
        value=token,
        max_age=ttl,
        httponly=True,
        samesite="lax",
    )
    return response
