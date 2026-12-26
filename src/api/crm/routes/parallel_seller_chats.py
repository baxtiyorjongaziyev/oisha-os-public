"""Tie a seller's own Telegram chat to a deal, untie it, and ask Oisha for advice about it."""
import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api import security
from src.api.crm.navigation import same_origin
from src.api.rbac import (
    Permission,
    Principal,
    Role,
    has_permission,
    require_permissions,
)
from src.services.core.crm.parallel import runtime
from src.services.core.crm.seller_chats import advice, data, enabled, intake, view

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_WRITE = require_permissions(Permission.LEAD_WRITE)
_advice: dict[int, tuple] = {}  # link -> (its messages, advice): the same question is asked once
_asking: dict[int, asyncio.Lock] = {}


def _account(principal) -> int:
    """Telegram id of the seller who is signed in; everybody else has no own chats here."""
    if not enabled() or principal.role is not Role.SELLER or not principal.subject.isdecimal():
        raise HTTPException(404, "Ulangan Telegram yoʻq", headers=_HEADERS)
    return int(principal.subject)


def can_tie(principal) -> bool:
    return enabled() and principal.role is Role.SELLER and principal.subject.isdecimal()


async def _check(request, lead_id, principal):
    """Live ownership of the deal, then the sign-in itself."""
    from .parallel_chats import _final_owner

    await runtime.owned_lead(await runtime.get_store(), lead_id, principal)
    await _final_owner(runtime.get_remote(), lead_id, principal, [])
    if security.authorize_connection(request) != principal:
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=_HEADERS)


async def _link(lead_id, link_id):
    link = await view.find(lead_id, link_id)
    if not link:
        raise HTTPException(404, "Suhbat topilmadi", headers=_HEADERS)
    return link


@router.get("/seller-chats/waiting")
async def waiting(principal: Principal = _WRITE):
    rows = intake.waiting(_account(principal))
    return JSONResponse({"chats": rows}, headers=_HEADERS)


class Tie(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{32}$")


@router.post("/leads/{lead_id}/seller-chats/tie")
async def tie(lead_id: int, body: Tie, request: Request, principal: Principal = _WRITE):
    same_origin(request)
    seller = _account(principal)
    await _check(request, lead_id, principal)
    db = await data.store()
    if not await intake.sellers_lead(db, seller, lead_id) or not await intake.tie(db, seller, body.key, lead_id):
        raise HTTPException(404, "Suhbat topilmadi. Mijoz yana yozganda roʻyxatda chiqadi.", headers=_HEADERS)
    return JSONResponse({"ok": True}, headers=_HEADERS)


@router.post("/leads/{lead_id}/seller-chats/{link_id}/forget")
async def forget(lead_id: int, link_id: int, request: Request, principal: Principal = _WRITE):
    same_origin(request)
    await _check(request, lead_id, principal)
    link = await _link(lead_id, link_id)
    if principal.subject != str(link["seller"]) and not has_permission(principal, Permission.USERS_MANAGE_LIMITED):
        raise HTTPException(403, "Suhbatni faqat egasi yoki rahbar uzadi.", headers=_HEADERS)
    await data.forget(await data.store(), link["seller"], link["chat"])
    _advice.pop(link_id, None)
    return JSONResponse({"ok": True}, headers=_HEADERS)


@router.post("/leads/{lead_id}/seller-chats/{link_id}/advice")
async def ask(lead_id: int, link_id: int, request: Request, principal: Principal = _WRITE):
    same_origin(request)
    await _check(request, lead_id, principal)
    link = await _link(lead_id, link_id)
    async with _asking.setdefault(link_id, asyncio.Lock()):
        rows, _ = await data.messages(await data.store(), link["seller"], link["chat"], 1, view.PAGE)
        if not rows:
            raise HTTPException(409, "Suhbatda hali xabar yoʻq.", headers=_HEADERS)
        known = _advice.get(link_id)
        result = known[1] if known and known[0] == rows else await advice.advise(rows)
        if result is None:
            raise HTTPException(503, "Oisha hozir maslahat bera olmadi. Keyinroq soʻrang.", headers=_HEADERS)
        _advice[link_id] = (rows, result)
    await _check(request, lead_id, principal)
    await _link(lead_id, link_id)
    return JSONResponse(result, headers=_HEADERS)
