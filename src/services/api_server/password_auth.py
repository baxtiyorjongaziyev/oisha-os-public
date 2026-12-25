"""Email + parol bilan kirish va egasi uchun parolni oʻrnatish sahifasi.

- ``POST /api/auth/email/login`` — faqat mavjud hisoblar; 5 xato urinishdan keyin
  15 daqiqa blok. Egasi kirganda va egasining emaili bloklanganda Telegram xabari.
- ``GET/POST /api/auth/password/setup`` — faqat Telegram orqali kirgan egasi
  (``OWNER_ID``) bir martalik forma orqali oʻz email + parolini qoʻyadi.
"""
from __future__ import annotations

import html
import logging
import time
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.background import BackgroundTask

from src.api import owner_password as op
from src.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["password-auth"])
LOGIN_URL = "/api/auth/telegram/login?next=" + op.SETUP_PATH


def _alert(text: Optional[str]) -> Optional[BackgroundTask]:
    """Javob yuborilgach egasiga Telegram xabari (kirish kutib turmaydi)."""
    return BackgroundTask(op.send_owner_alert, text) if text else None


def _client_ip(request: Request) -> str:
    return (request.client.host if request.client else "") or "unknown"


def _set_cookie(response, token: str) -> None:
    from src.api import auth_service

    response.set_cookie(
        key="oisha_token", value=token, max_age=auth_service.SESSION_TTL_SECONDS,
        httponly=True, secure=False, samesite="lax", path="/",
    )


def _lockout_text(email: str, ip: str) -> Optional[str]:
    """Egasi emaili yoki bitta IP bloklangan paytda bir martalik ogohlantirish matni."""
    from src.api import web_auth_store as store

    now = time.time()
    email_hits = len(store._recent_failures(f"e:{email}", now))
    ip_hits = len(store._recent_failures(f"i:{ip}", now))
    owner_email = op.current_owner_email()
    if (email_hits == store._EMAIL_FAIL_LIMIT and owner_email and email == owner_email) or (
        ip_hits == store._IP_FAIL_LIMIT
    ):
        return op.lockout_alert_text(email, ip)
    return None


@router.post("/api/auth/email/login")
async def email_login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    next: Optional[str] = Form(None),
):
    """Email + parol bilan kirish. Faqat mavjud hisoblar; roʼyxatdan oʼtish yoʼq."""
    from src.api import auth_service
    from src.api import web_auth_store
    from src.api.security import _session_secret
    from src.services.api_server.oauth import _safe_redirect_target

    clean_email = (email or "").strip().lower()[:254]
    ip = _client_ip(request)
    if web_auth_store.login_throttled(clean_email, ip):
        raise HTTPException(status_code=429, detail="Juda koʼp urinish. 15 daqiqadan keyin qayta urinib koʼring")

    user = web_auth_store.authenticate_email(clean_email, password or "")
    jwt_secret = _session_secret()
    if not user or not jwt_secret:
        web_auth_store.record_login_failure(clean_email, ip)
        return JSONResponse(
            {"detail": "Email yoki parol notoʼgʼri"}, status_code=401,
            background=_alert(_lockout_text(clean_email, ip)),
        )

    web_auth_store.clear_login_failures(clean_email)
    role = str(user.get("role") or "targetolog")
    session_jwt = auth_service.issue_session_jwt(
        user_id=int(user["id"]),
        username=user["email"],
        first_name=user.get("name") or user["email"],
        role=role,
        secret=jwt_secret,
        ttl_seconds=auth_service.SESSION_TTL_SECONDS,
        auth_method="pwd",
    )
    text = None
    if role == "owner":
        logger.info("[PANEL-PAROL] Egasi email bilan kirdi")
        text = op.login_alert_text(clean_email, ip, request.headers.get("user-agent", ""))
    response = RedirectResponse(url=_safe_redirect_target(next), status_code=303, background=_alert(text))
    _set_cookie(response, session_jwt)
    return response


def _session_kind(request: Request) -> str:
    """Qaytaradi: owner (Telegram egasi), pwd (parol sessiyasi), other yoki anon."""
    from src.api import auth_service
    from src.api.security import _session_secret

    token = request.cookies.get("oisha_token", "")
    secret = _session_secret()
    if not token or not secret:
        return "anon"
    payload = auth_service.decode_session_jwt(token, secret)
    if not payload:
        return "anon"
    if str(payload.get("role") or "") != "owner":
        return "other"
    if payload.get("amr") == "pwd":
        return "pwd"
    # Uzoq saqlangan sessiya parolni almashtira olmaydi: oxirgi 12 soatdagi Telegram kirish kerak.
    issued = payload.get("iat")
    if type(issued) is not int or time.time() - issued > auth_service.SESSION_TTL_SECONDS:
        return "anon"
    owner_id = str(getattr(settings, "OWNER_ID", "") or "").strip()
    return "owner" if owner_id and str(payload.get("sub") or "") == owner_id else "other"


def _guard(request: Request):
    kind = _session_kind(request)
    if kind == "owner":
        return None
    if kind == "anon":
        return RedirectResponse(LOGIN_URL, status_code=303, headers={"Cache-Control": "no-store"})
    if kind == "pwd":
        body = (
            "Parolni almashtirish uchun Telegram orqali kiring. "
            f'<a href="{html.escape(LOGIN_URL)}">Telegram orqali kirish</a>'
        )
        return _page("Telegram bilan tasdiqlang", body, status=403)
    return _page("Ruxsat yoʻq", "Bu sahifa faqat Oisha egasi uchun.", status=403)


@router.get(op.SETUP_PATH)
async def password_setup_form(request: Request):
    blocked = _guard(request)
    if blocked is not None:
        return blocked
    return _form(op.issue_setup_token(), email=op.current_owner_email())


@router.post(op.SETUP_PATH)
async def password_setup_submit(
    request: Request,
    token: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    confirm: str = Form(""),
):
    blocked = _guard(request)
    if blocked is not None:
        return blocked
    if not op.setup_token_valid(token):
        return _form(op.issue_setup_token(), email=email, error="Forma muddati oʻtdi. Qaytadan kiriting.")
    error = op.validate(email, password, confirm)
    if error:
        return _form(token, email=email, error=error)
    if not op.consume_setup_token(token):
        return _form(op.issue_setup_token(), email=email, error="Forma muddati oʻtdi. Qaytadan kiriting.")
    try:
        result = op.set_owner_credentials(email, password)
    except op.EmailTakenError:
        return _form(op.issue_setup_token(), email=email, error=op.EMAIL_TAKEN_TEXT)
    except ValueError:
        logger.warning("[PANEL-PAROL] Parol saqlanmadi", exc_info=True)
        return _form(op.issue_setup_token(), email=email, error="Parolni saqlab boʻlmadi. Qaytadan urinib koʻring.")
    logger.info("[PANEL-PAROL] Egasi paroli %s", "oʻrnatildi" if result["created"] else "yangilandi")
    body = (
        f"Endi <b>{html.escape(result['email'])}</b> va yangi parol bilan kira olasiz.<br><br>"
        '<a class="btn" href="/api/crm/parallel/console">Panelga oʻtish</a>'
    )
    return _page("Parol saqlandi ✅", body, background=_alert(op.setup_alert_text(result["email"], result["created"])))


def _form(token: str, email: str = "", error: str = "") -> HTMLResponse:
    err = f'<div class="err">{html.escape(error)}</div>' if error else ""
    current = op.current_owner_email()
    note = (
        f"Hozirgi email: <b>{html.escape(current)}</b>. Yangi parol eskisining oʻrnini oladi."
        if current else "Hali parol oʻrnatilmagan."
    )
    body = f"""<p class="sub">{note}</p>{err}
<form method="POST" action="{op.SETUP_PATH}" autocomplete="on">
  <input type="hidden" name="token" value="{html.escape(token, quote=True)}">
  <label>Email</label>
  <input class="inp" type="email" name="email" required maxlength="254" autocomplete="username"
         value="{html.escape(email or '', quote=True)}">
  <label>Yangi parol (kamida {op.MIN_LENGTH} belgi)</label>
  <input class="inp" type="password" name="password" required minlength="{op.MIN_LENGTH}"
         maxlength="{op.MAX_LENGTH}" autocomplete="new-password">
  <label>Parolni takrorlang</label>
  <input class="inp" type="password" name="confirm" required minlength="{op.MIN_LENGTH}"
         maxlength="{op.MAX_LENGTH}" autocomplete="new-password">
  <button class="btn" type="submit">Saqlash</button>
</form>
<p class="sub small">Forma 15 daqiqa amal qiladi va bir marta ishlaydi.</p>"""
    return _page("Panel uchun parol", body)


def _page(title: str, body: str, status: int = 200, background=None) -> HTMLResponse:
    content = f"""<!DOCTYPE html>
<html lang="uz"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="referrer" content="no-referrer"><title>{html.escape(title)}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f172a;
  color: #f8fafc; display: flex; justify-content: center; align-items: center; min-height: 100vh;
  margin: 0; padding: 16px; box-sizing: border-box; }}
.card {{ background: #1e293b; padding: 28px; border-radius: 16px; max-width: 420px; width: 100%;
  border: 1px solid #334155; box-sizing: border-box; }}
h2 {{ margin: 0 0 8px; font-size: 21px; }}
.sub {{ color: #94a3b8; font-size: 13px; line-height: 1.45; }}
.small {{ font-size: 11px; margin-top: 14px; }}
label {{ display: block; font-size: 12px; color: #cbd5e1; margin: 12px 0 5px; }}
.inp {{ width: 100%; padding: 10px 12px; background: #0f172a; border: 1px solid #334155; border-radius: 8px;
  color: #fff; font-size: 14px; box-sizing: border-box; }}
.btn {{ display: inline-block; width: 100%; margin-top: 16px; padding: 11px; border: none; border-radius: 8px;
  background: #2563eb; color: #fff; font-weight: 600; font-size: 14px; text-align: center;
  text-decoration: none; cursor: pointer; box-sizing: border-box; }}
.err {{ background: rgba(239,68,68,.15); border: 1px solid #ef4444; color: #fca5a5; padding: 10px;
  border-radius: 8px; font-size: 13px; margin: 10px 0; }}
a {{ color: #38bdf8; }}
</style></head>
<body><div class="card"><h2>{html.escape(title)}</h2>{body}</div></body></html>"""
    return HTMLResponse(content, status_code=status, headers={"Cache-Control": "no-store"}, background=background)
