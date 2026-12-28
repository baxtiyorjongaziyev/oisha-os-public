"""AI Chat Manager paneli (`/api/chat/`) — Dialoglar, agent sozlamalari, zayavkalar.

Reveo oʻrniga oʻzimizning yechim (docs/reveo-clone-spec.md, 1-bosqich).
Sahifa `/api/` ostida, chunki production proxy faqat `/api/*` ni FastAPIʼga
yuboradi. Operator yuborgan xabar haqiqatan mijozga ketadi — shuning uchun
`TELEGRAM_SEND` ruxsati kerak; AI hech qachon oʻzi yubormaydi.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from src.api.rbac import Permission, Principal, require_permissions
from src.api.routes.chat_manager_dialogs_page import PAGE as _PAGE
from src.api.routes.state import api_state
from src.services.core.chat_manager import store
from src.services.core.chat_manager.prompt import build_instructions

router = APIRouter(tags=["chat-manager"])
logger = logging.getLogger(__name__)

_READ = Permission.LEAD_READ_ALL


class ModeChange(BaseModel):
    mode: str


class StarChange(BaseModel):
    starred: bool


class OutgoingMessage(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def _dialog_or_404(dialog_id: int) -> Dict[str, Any]:
    dialog = store.get_dialog(dialog_id)
    if dialog is None:
        raise HTTPException(status_code=404, detail="Dialog topilmadi")
    return dialog


@router.get("/api/chat/", response_class=HTMLResponse)
async def chat_page(request: Request):
    if not request.cookies.get("oisha_token"):
        return RedirectResponse(url="/api/auth/telegram/login")
    return HTMLResponse(_PAGE)


@router.get("/api/chat/dialogs")
async def dialogs(
    filter: str = "all",
    q: str = "",
    principal: Principal = require_permissions(_READ),
):
    try:
        items = await asyncio.to_thread(store.list_dialogs, filter_key=filter, query=q)
    except ValueError:
        raise HTTPException(status_code=422, detail="Nomaʼlum filtr")
    counts = await asyncio.to_thread(store.dialog_counts)
    return {"dialogs": items, "counts": counts}


@router.get("/api/chat/dialogs/{dialog_id}")
async def dialog_detail(dialog_id: int, principal: Principal = require_permissions(_READ)):
    dialog = await asyncio.to_thread(_dialog_or_404, dialog_id)
    messages = await asyncio.to_thread(store.get_messages, dialog_id)
    requests_ = await asyncio.to_thread(store.list_requests, dialog_id)
    await asyncio.to_thread(store.mark_read, dialog_id)
    return {"dialog": dialog, "messages": messages, "requests": requests_}


@router.post("/api/chat/dialogs/{dialog_id}/mode")
async def change_mode(
    dialog_id: int,
    body: ModeChange,
    principal: Principal = require_permissions(Permission.LEAD_WRITE),
):
    if body.mode not in store.MODES:
        raise HTTPException(status_code=422, detail="Nomaʼlum rejim")
    if not await asyncio.to_thread(store.set_mode, dialog_id, body.mode):
        raise HTTPException(status_code=404, detail="Dialog topilmadi")
    return {"ok": True, "mode": body.mode}


@router.post("/api/chat/dialogs/{dialog_id}/star")
async def change_star(
    dialog_id: int,
    body: StarChange,
    principal: Principal = require_permissions(Permission.LEAD_WRITE),
):
    if not await asyncio.to_thread(store.set_starred, dialog_id, body.starred):
        raise HTTPException(status_code=404, detail="Dialog topilmadi")
    return {"ok": True}


async def _send_telegram(external_id: str, text: str) -> None:
    client = api_state.user_client
    if client is None:
        raise HTTPException(status_code=503, detail="Telegram ulanmagan")
    await client.send_message(int(external_id), text)


async def _send_instagram(external_id: str, text: str) -> None:
    from src.services.core.instagram_agent import send_ig_reply
    from src.settings import settings

    token = os.environ.get("META_PAGE_ACCESS_TOKEN", "").strip() or (
        settings.META_PAGE_ACCESS_TOKEN.get_secret_value()
        if settings.META_PAGE_ACCESS_TOKEN else ""
    )
    if not token:
        raise HTTPException(status_code=503, detail="Instagram ulanmagan")
    if not await asyncio.to_thread(send_ig_reply, external_id, text, token, True):
        raise HTTPException(status_code=502, detail="Instagram xabarni qabul qilmadi")


@router.post("/api/chat/dialogs/{dialog_id}/send")
async def send_message(
    dialog_id: int,
    body: OutgoingMessage,
    principal: Principal = require_permissions(Permission.TELEGRAM_SEND),
):
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Xabar boʻsh")
    dialog = await asyncio.to_thread(_dialog_or_404, dialog_id)
    sender = _send_telegram if dialog["channel"] == "telegram" else _send_instagram
    try:
        await sender(dialog["external_id"], text)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - surface channel failure, never fake success
        logger.warning("[chat-manager] send failed dialog=%s: %s", dialog_id, exc)
        raise HTTPException(status_code=502, detail="Xabar yuborilmadi")
    # Userbot handleri faqat kiruvchi xabarni koʻradi, shuning uchun panel
    # yuborganini shu yerda yozamiz. Operator yozdi — dialog operatorga oʻtadi.
    await asyncio.to_thread(
        store.record_message, dialog["channel"], dialog["external_id"], text,
        direction="out", author="operator",
    )
    await asyncio.to_thread(store.set_mode, dialog_id, "operator")
    return {"ok": True}


@router.get("/api/chat/analitika", response_class=HTMLResponse)
async def analytics_page(request: Request):
    if not request.cookies.get("oisha_token"):
        return RedirectResponse(url="/api/auth/telegram/login")
    from src.api.routes.chat_manager_analytics_page import PAGE

    return HTMLResponse(PAGE)


@router.get("/api/chat/analytics")
async def analytics_data(
    days: int = 7,
    channel: str = "",
    principal: Principal = require_permissions(_READ),
):
    from src.services.core.chat_manager import analytics

    try:
        return await asyncio.to_thread(analytics.build, days, channel)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


class RequestStatusChange(BaseModel):
    status: str


_HAS_PHONE = {"": None, "yes": True, "no": False}


@router.get("/api/chat/zayavkalar", response_class=HTMLResponse)
async def requests_page(request: Request):
    if not request.cookies.get("oisha_token"):
        return RedirectResponse(url="/api/auth/telegram/login")
    from src.api.routes.chat_manager_requests_page import PAGE

    return HTMLResponse(PAGE)


@router.get("/api/chat/requests")
async def requests_list(
    category: str = "",
    status: str = "",
    contact: str = "",
    q: str = "",
    principal: Principal = require_permissions(_READ),
):
    if contact not in _HAS_PHONE:
        raise HTTPException(status_code=422, detail="Nomaʼlum kontakt filtri")
    try:
        items = await asyncio.to_thread(
            store.list_requests,
            category=category, status=status, has_phone=_HAS_PHONE[contact], query=q,
        )
    except ValueError:
        raise HTTPException(status_code=422, detail="Nomaʼlum filtr")
    counts = await asyncio.to_thread(store.request_counts)
    return {
        "requests": items,
        "counts": counts,
        "categories": store.REQUEST_CATEGORIES,
        "statuses": {"open": "Ochiq", "taken": "Ishda", "done": "Yopildi"},
    }


@router.post("/api/chat/requests/{request_id}/status")
async def change_request_status(
    request_id: int,
    body: RequestStatusChange,
    principal: Principal = require_permissions(Permission.LEAD_WRITE),
):
    if body.status not in store.REQUEST_STATUSES:
        raise HTTPException(status_code=422, detail="Nomaʼlum holat")
    if not await asyncio.to_thread(store.set_request_status, request_id, body.status):
        raise HTTPException(status_code=404, detail="Zayavka topilmadi")
    return {"ok": True, "status": body.status}


@router.get("/api/chat/settings")
async def get_agent_settings(principal: Principal = require_permissions(_READ)):
    data = await asyncio.to_thread(store.get_settings)
    knowledge = await asyncio.to_thread(store.list_knowledge)
    return {"settings": data, "instructions": build_instructions(data, knowledge)}


@router.put("/api/chat/settings")
async def put_agent_settings(
    body: Dict[str, Any],
    principal: Principal = require_permissions(Permission.USERS_MANAGE_LIMITED),
):
    try:
        data = await asyncio.to_thread(store.update_settings, body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    knowledge = await asyncio.to_thread(store.list_knowledge)
    return {"settings": data, "instructions": build_instructions(data, knowledge)}


class KnowledgeEntry(BaseModel):
    title: str = Field(max_length=200)
    body: str = Field(max_length=4000)


class TestTurn(BaseModel):
    role: str = Field(pattern="^(client|agent)$")
    text: str = Field(min_length=1, max_length=2000)


class TestMessage(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: List[TestTurn] = Field(default_factory=list, max_length=20)


@router.get("/api/chat/sozlamalar", response_class=HTMLResponse)
async def settings_page(request: Request):
    if not request.cookies.get("oisha_token"):
        return RedirectResponse(url="/api/auth/telegram/login")
    from src.api.routes.chat_manager_settings_page import PAGE

    return HTMLResponse(PAGE)


@router.get("/api/chat/knowledge")
async def knowledge_list(principal: Principal = require_permissions(_READ)):
    return {"entries": await asyncio.to_thread(store.list_knowledge)}


@router.post("/api/chat/knowledge")
async def knowledge_add(
    body: KnowledgeEntry,
    principal: Principal = require_permissions(Permission.USERS_MANAGE_LIMITED),
):
    try:
        entry_id = await asyncio.to_thread(store.add_knowledge, body.title, body.body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True, "id": entry_id}


@router.put("/api/chat/knowledge/{entry_id}")
async def knowledge_update(
    entry_id: int,
    body: KnowledgeEntry,
    principal: Principal = require_permissions(Permission.USERS_MANAGE_LIMITED),
):
    try:
        found = await asyncio.to_thread(store.update_knowledge, entry_id, body.title, body.body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not found:
        raise HTTPException(status_code=404, detail="Yozuv topilmadi")
    return {"ok": True}


@router.delete("/api/chat/knowledge/{entry_id}")
async def knowledge_delete(
    entry_id: int,
    principal: Principal = require_permissions(Permission.USERS_MANAGE_LIMITED),
):
    if not await asyncio.to_thread(store.delete_knowledge, entry_id):
        raise HTTPException(status_code=404, detail="Yozuv topilmadi")
    return {"ok": True}


@router.post("/api/chat/test")
async def test_reply(
    body: TestMessage,
    principal: Principal = require_permissions(Permission.LEAD_WRITE),
):
    """Joriy sozlamalar bilan namunaviy javob — hech kimga yuborilmaydi."""
    from src.services.core.chat_manager import responder
    from src.services.utils.free_ai_router import (
        AllProvidersUnavailableError,
        get_free_ai_router,
    )

    try:
        history = [
            {"author": "client" if t.role == "client" else "ai_draft", "text": t.text}
            for t in body.history
        ]
        reply = await responder.draft_reply(get_free_ai_router(), body.message, history)
    except AllProvidersUnavailableError:
        raise HTTPException(status_code=503, detail="AI hozir mavjud emas")
    return {"reply": reply}


@router.post("/api/chat/extract")
async def extract_now(
    principal: Principal = require_permissions(Permission.USERS_MANAGE_LIMITED),
):
    """Zayavka ajratishni darhol ishga tushiradi (jim turish shartisiz)."""
    from src.services.core.chat_manager import extractor
    from src.services.utils.free_ai_router import get_free_ai_router

    amocrm: Optional[Any] = api_state.amocrm_instance
    created = await extractor.run_cycle(get_free_ai_router(), amocrm, min_idle_sec=0)
    return {"ok": True, "created": created}
