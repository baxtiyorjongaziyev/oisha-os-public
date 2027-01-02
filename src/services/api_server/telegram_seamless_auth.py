"""Seamless Telegram Authentication for Oisha-OS (Deep Link + OTP fallback)."""
from __future__ import annotations

import logging
import os
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from src.api import auth_service, owner_password
from src.services.api_server.login_page import login_response
from src.api.web_auth_store import (
    create_tg_login_state,
    poll_tg_login_state,
)
from src.api.crm.navigation import otp_destination
from src.settings import settings

logger = logging.getLogger(__name__)


def _get_jwt_secret() -> str:
    """Return active JWT secret or raise 503 if unconfigured."""
    raw_secret = os.environ.get("JWT_SECRET") or getattr(settings, "JWT_SECRET", "")
    jwt_secret = str(
        getattr(raw_secret, "get_secret_value", lambda: raw_secret)()
        if hasattr(raw_secret, "get_secret_value")
        else raw_secret or ""
    ).strip()
    if not jwt_secret or len(jwt_secret.encode("utf-8")) < 32:
        logger.error("[WEB-AUTH] JWT_SECRET is not configured or shorter than 32 bytes")
        raise HTTPException(
            status_code=503,
            detail="Session signing secret (JWT_SECRET) is not configured or too short (min 32 bytes)",
        )
    return jwt_secret


def _set_auth_cookie(response: RedirectResponse | JSONResponse, token: str, ttl: int) -> None:
    """Attach secure session cookie to response."""
    response.set_cookie(
        key="oisha_token",
        value=token,
        max_age=ttl,
        httponly=True,
        samesite="lax",
        path="/",
    )


def handle_telegram_poll(state: str, next: Optional[str] = None) -> JSONResponse:
    """Check pending login state and return session cookie when approved."""
    from src.services.api_server.oauth import _safe_redirect_target

    clean_state = str(state or "").strip()
    if not clean_state:
        return JSONResponse({"status": "invalid"}, status_code=400)

    data = poll_tg_login_state(clean_state)
    if not data or data.get("status") == "expired":
        return JSONResponse({"status": "expired"})
    if data.get("status") != "approved":
        return JSONResponse({"status": "pending"})

    jwt_secret = _get_jwt_secret()
    ttl = auth_service.session_ttl(data.get("user_id"), data.get("role"))
    token = auth_service.issue_session_jwt(
        user_id=int(data.get("user_id") or 1),
        username=data.get("username") or "telegram_user",
        first_name=data.get("first_name") or "User",
        role=data.get("role") or "client",
        secret=jwt_secret,
        ttl_seconds=ttl,
    )
    target = _safe_redirect_target(data.get("next_url") or next)
    resp = JSONResponse({"status": "approved", "redirect_url": target})
    _set_auth_cookie(resp, token, ttl)
    return resp


def handle_telegram_otp(otp: str, next: Optional[str] = None) -> RedirectResponse | HTMLResponse:
    """Authenticate using a 6-digit Telegram OTP code."""
    from src.services.api_server.oauth import _safe_redirect_target

    clean_code = str(otp or "").strip().replace(" ", "").replace("-", "")
    if not clean_code or not clean_code.isdigit():
        return render_telegram_login_response(next, error="Kod 6 ta raqamdan iborat boʻlishi kerak.", status_code=400)

    data = poll_tg_login_state(f"otp_{clean_code}")
    if not data or data.get("status") != "approved":
        return render_telegram_login_response(
            next, error="Kod notoʻgʻri yoki muddati oʻtgan. Botga /login deb yozib, yangi kod oling.", status_code=401)

    jwt_secret = _get_jwt_secret()
    ttl = auth_service.session_ttl(data.get("user_id"), data.get("role"))
    token = auth_service.issue_session_jwt(
        user_id=int(data.get("user_id") or 1),
        username=data.get("username") or "telegram_user",
        first_name=data.get("first_name") or "User",
        role=data.get("role") or "client",
        secret=jwt_secret,
        ttl_seconds=ttl,
    )
    redirect_candidate = otp_destination(next, data.get("role")) or (data.get("next_url") or next)
    # The bot generates its code independently of the browser's requested page.
    # The setup endpoint itself also requires a fresh session for the configured owner ID.
    if next == owner_password.SETUP_PATH and data.get("role") == "owner":
        redirect_candidate = owner_password.SETUP_PATH
    target = _safe_redirect_target(redirect_candidate)
    resp = RedirectResponse(url=target, status_code=303)
    _set_auth_cookie(resp, token, ttl)
    return resp


def render_telegram_login_response(
    next: Optional[str] = None, *, error: str = "", status_code: int = 200,
    email: str = "", error_field: str = "otp", background=None,
) -> HTMLResponse:
    """Keep return paths whitelisted across password, Telegram and code sign-in."""
    from src.services.api_server.oauth import _safe_login_next

    target = _safe_login_next(next)
    state = create_tg_login_state(next_url=target or "/", ttl=600)
    bot = str(getattr(settings, "BOT_USERNAME", "jonairobot")).lstrip("@")
    return login_response(
        "login.html", status=status_code, background=background,
        target=target, recovery=target == owner_password.SETUP_PATH,
        setup_path=owner_password.SETUP_PATH, bot=bot, state=state,
        error=error, email=email, error_field=error_field,
    )
