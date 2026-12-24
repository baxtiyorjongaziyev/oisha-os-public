"""Instagram obuna-darvoza oqimlari admini (`/api/chat/instagram-oqimlar`).

Kalit soʻz, matnlar va havola kodsiz oʻzgaradi. Sahifa `/api/` ostida, chunki
production proxy faqat `/api/*` ni FastAPIʼga yuboradi.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from src.api.rbac import Permission, Principal, require_permissions
from src.services.core.instagram import follow_gate_store as store

router = APIRouter(tags=["instagram-flows"])
_READ = Permission.LEAD_READ_ALL
_WRITE = Permission.USERS_MANAGE_LIMITED


@router.get("/api/chat/instagram-oqimlar", response_class=HTMLResponse)
async def flows_page(request: Request):
    if not request.cookies.get("oisha_token"):
        return RedirectResponse(url="/api/auth/telegram/login")
    from src.api.routes.instagram_flows_page import PAGE

    return HTMLResponse(PAGE)


@router.get("/api/chat/instagram-flows")
async def list_flows(principal: Principal = require_permissions(_READ)):
    flows = await asyncio.to_thread(store.list_flows)
    stats = await asyncio.to_thread(store.flow_stats)
    return {"flows": flows, "stats": {str(k): v for k, v in stats.items()},
            "defaults": store.DEFAULT_TEXTS}


@router.post("/api/chat/instagram-flows")
async def create_flow(body: Dict[str, Any], principal: Principal = require_permissions(_WRITE)):
    try:
        return {"flow": await asyncio.to_thread(store.save_flow, body)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.put("/api/chat/instagram-flows/{flow_id}")
async def update_flow(flow_id: int, body: Dict[str, Any], principal: Principal = require_permissions(_WRITE)):
    try:
        return {"flow": await asyncio.to_thread(store.save_flow, body, flow_id)}
    except store.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except LookupError:
        raise HTTPException(status_code=404, detail="Oqim topilmadi")


@router.delete("/api/chat/instagram-flows/{flow_id}")
async def delete_flow(flow_id: int, principal: Principal = require_permissions(_WRITE)):
    if not await asyncio.to_thread(store.delete_flow, flow_id):
        raise HTTPException(status_code=404, detail="Oqim topilmadi")
    return {"ok": True}
