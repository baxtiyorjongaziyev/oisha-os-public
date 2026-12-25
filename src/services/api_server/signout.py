"""«Hamma qurilmadan chiqish»: egasining shu paytgacha ochilgan barcha kirishlarini bekor qiladi."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from src.api import web_auth_store
from src.api.rbac import Permission, Principal, Role, require_permissions
from src.services.api_server.password_auth import _page

logger = logging.getLogger(__name__)
router = APIRouter(tags=["signout"])
PATH = "/api/auth/signout-everywhere"
PANEL = "/api/crm/parallel/console"
owner_access = require_permissions(Permission.USERS_MANAGE_ALL)


def _owner_only(principal: Principal) -> None:
    if principal.role is not Role.OWNER or principal.auth_type != "session":
        raise HTTPException(403, "Bu sahifa faqat Oisha egasi uchun")


@router.get(PATH)
async def signout_form(principal: Principal = owner_access):
    _owner_only(principal)
    return _page("Hamma qurilmadan chiqish", f"""
<p class="sub">Sizning hisobingiz bilan ochilgan barcha kirishlar yopiladi: telefon, kompyuter va shu brauzer ham.
Keyin Telegram orqali qayta kirasiz. Xodimlarning kirishiga tegilmaydi.</p>
<form method="POST" action="{PATH}"><button class="btn" type="submit">Hammasidan chiqish</button></form>
<p class="sub"><a href="{PANEL}">Bekor qilish</a></p>""")


@router.post(PATH)
async def signout_everywhere(request: Request, principal: Principal = owner_access):
    _owner_only(principal)
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "Cross-origin operation denied")
    web_auth_store.revoke_role_sessions("owner")
    logger.info("[WEB-AUTH] Egasi hamma qurilmadan chiqdi")
    response = _page("Hamma qurilmadan chiqildi", f"""
<p class="sub">Eski kirishlarning hammasi yopildi.</p>
<a class="btn" href="/api/auth/telegram/login?next={PANEL}">Qayta kirish</a>""")
    response.delete_cookie("oisha_token", path="/")
    return response
