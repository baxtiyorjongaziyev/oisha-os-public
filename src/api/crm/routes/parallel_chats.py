"""Client chats inside the deal card. A seller reads only chats of their own deals."""
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api import security
from src.api.crm.navigation import same_origin
from src.api.crm.routes import parallel_seller_chats
from src.api.rbac import (
    Permission,
    Principal,
    require_any_permission,
    require_permissions,
)
from src.services.core.crm.parallel import chat_replies, chats, lead_identity, runtime
from src.services.core.crm.privacy_exclusions import is_private_chat, is_private_contact
from src.services.core.crm.seller_chats import view as seller_chats
from src.services.core.crm.tg_amo_bridge import runtime as bridge

router = APIRouter()
router.include_router(parallel_seller_chats.router)
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_READ = require_any_permission(Permission.LEAD_READ_ALL, Permission.LEAD_READ_ASSIGNED)
_FAILED = "Yozishmani amoCRMʼdan olib boʻlmadi. Keyinroq qayta oching."


async def _dialogs(lead_id, principal):
    """The deal is re-read from amoCRM: a deal given to another seller must hide its chats at once."""
    try:
        await runtime.owned_lead(await runtime.get_store(), lead_id, principal)
        remote = runtime.get_remote()
        lead = await remote.lead(lead_id)
        if not lead_identity.current(lead, lead_id) or not runtime.visible_to(lead, runtime.seller_scope(principal)):
            raise HTTPException(404, "Bitim topilmadi", headers=_HEADERS)
        return remote, *await chats.linked(remote, lead)
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **_HEADERS}
        raise
    except Exception as exc:
        raise HTTPException(503, _FAILED, headers=_HEADERS) from exc


def _same_access(request, principal):
    if security.authorize_connection(request) != principal:
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=_HEADERS)


async def _revalidate(lead_id, principal, dialogs):
    """Discard history if ownership, contact or channel bindings changed while awaiting it."""
    remote, current, unclear = await _dialogs(lead_id, principal)
    if any(dialog not in current for dialog in dialogs):
        raise HTTPException(404, "Suhbat ruxsati oʻzgardi. Kartani qayta oching.", headers=_HEADERS)
    # Link lookup also awaits the upstream API. Make the final awaited read the
    # owner/contact check, then recheck the principal synchronously in the route.
    await _final_owner(remote, lead_id, principal, dialogs)
    return unclear + max(0, len(current) - chats.MAX_CHATS)


async def _final_owner(remote, lead_id, principal, dialogs):
    try:
        lead = await remote.lead(lead_id)
        if not lead_identity.current(lead, lead_id) or not runtime.visible_to(lead, runtime.seller_scope(principal)):
            raise HTTPException(404, "Bitim topilmadi", headers=_HEADERS)
        contacts = {ref["id"] for ref in (lead.get("_embedded") or {}).get("contacts", [])
                    if isinstance(ref, dict) and type(ref.get("id")) is int}
        if any(d.contact not in contacts or is_private_contact(lead_id=lead_id, contact_id=d.contact)
               or is_private_chat(d.chat, None) for d in dialogs):
            raise HTTPException(404, "Suhbat topilmadi", headers=_HEADERS)
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **_HEADERS}
        raise
    except Exception as exc:
        raise HTTPException(503, _FAILED, headers=_HEADERS) from exc


async def _own_telegram(reading):
    try:
        return await reading
    except Exception as exc:
        raise HTTPException(503, _FAILED, headers=_HEADERS) from exc


@router.get("/leads/{lead_id}/chats")
async def lead_chats(lead_id: int, request: Request, principal: Principal = _READ):
    remote, dialogs, _ = await _dialogs(lead_id, principal)
    result = await chats.read_all(remote, bridge.get_amojo(), dialogs)
    own = await _own_telegram(seller_chats.cards(lead_id, principal))
    unclear = await _revalidate(lead_id, principal, dialogs[:chats.MAX_CHATS])
    _same_access(request, principal)
    for dialog, card in zip(dialogs, result):
        why = chat_replies.why_not(principal, dialog, card["problem"])
        card["reply"] = {"on": not why, "why": why}
    more = {"can_tie": True} if parallel_seller_chats.can_tie(principal) else {}
    return JSONResponse({"chats": own + result, "unclear": unclear, **more},
                        headers=_HEADERS)


@router.get("/leads/{lead_id}/chats/{chat_id}")
async def older_messages(lead_id: int, chat_id: str, request: Request,
                         page: int = Query(2, ge=1, le=chats.MAX_PAGE), principal: Principal = _READ):
    remote, dialogs, _ = await _dialogs(lead_id, principal)
    if chat_id.startswith("seller-"):
        result = await _own_telegram(seller_chats.older(lead_id, chat_id, principal, page))
        if result is None:
            raise HTTPException(404, "Suhbat topilmadi", headers=_HEADERS)
        await _revalidate(lead_id, principal, [])
        _same_access(request, principal)
        return JSONResponse(result, headers=_HEADERS)
    dialog = next((d for d in dialogs if d.chat == chat_id), None)
    if dialog is None:
        raise HTTPException(404, "Suhbat topilmadi", headers=_HEADERS)
    result = await chats.read(remote, bridge.get_amojo(), dialog, page)
    await _revalidate(lead_id, principal, [dialog])
    _same_access(request, principal)
    return JSONResponse(result, headers=_HEADERS)


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    text: str = Field(min_length=1, max_length=chat_replies.MAX_TEXT)
    seen: str = Field(min_length=1, max_length=200)  # newest message on the seller's screen


@router.post("/leads/{lead_id}/chats/{chat_id}/reply")
async def reply(lead_id: int, chat_id: str, body: Reply, request: Request,
                principal: Principal = require_permissions(Permission.LEAD_WRITE)):
    same_origin(request)
    if not body.text.strip():
        raise HTTPException(422, "Xabar matni boʻsh.", headers=_HEADERS)
    _, dialogs, _ = await _dialogs(lead_id, principal)
    dialog = next((d for d in dialogs if d.chat == chat_id), None)
    if dialog is None:
        raise HTTPException(404, "Suhbat topilmadi", headers=_HEADERS)

    async def recheck():
        await _revalidate(lead_id, principal, [dialog])
        _same_access(request, principal)

    try:
        result = await chat_replies.send(await runtime.get_store(), bridge.get_amojo(), dialog, principal,
                                         str(body.request_id), body.text, body.seen, recheck)
    except chat_replies.Refused as exc:
        raise HTTPException(409, str(exc), headers=_HEADERS) from exc
    return JSONResponse(result, headers=_HEADERS)


@router.get("/leads/{lead_id}/chat-replies/{request_id}")
async def reply_state(lead_id: int, request_id: UUID, principal: Principal = _READ):
    """What became of one press, for a browser that lost the answer. Never sends anything."""
    row = await chat_replies.find(await runtime.get_store(), str(request_id))
    if not row or row["lead_id"] != lead_id or row["actor"] != principal.subject:
        raise HTTPException(404, "Bunday xabar serverga yetib kelmagan.", headers=_HEADERS)
    return JSONResponse(chat_replies.public(row), headers=_HEADERS)
