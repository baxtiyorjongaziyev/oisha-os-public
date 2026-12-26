"""Instagram kalit soʻz qoidalari API: qoʻshish, oʻzgartirish, yoqish/oʻchirish va javoblar holati."""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from src.api.rbac import Permission, Principal, require_permissions
from src.services.core.instagram import keyword_store as store

router = APIRouter(prefix="/api/chat/instagram-rules", tags=["instagram-rules"])
_READ = Permission.LEAD_READ_ALL
_WRITE = Permission.USERS_MANAGE_LIMITED


async def _save(body: Dict[str, Any], rule_id: int | None = None) -> dict:
    if body.get("active") is True and not os.environ.get("META_APP_ID", "").strip():
        raise HTTPException(status_code=422, detail="META_APP_ID sozlanmagan: oʻz xabarimizni sotuvchinikidan ajratib boʻlmaydi")
    try:
        return {"rule": await asyncio.to_thread(store.save_rule, body, rule_id)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except LookupError:
        raise HTTPException(status_code=404, detail="Qoida topilmadi")


@router.get("")
async def list_rules(principal: Principal = require_permissions(_READ)):
    return {"rules": await asyncio.to_thread(store.list_rules)}


@router.get("/status")
async def rules_status(limit: int = 50, principal: Principal = require_permissions(_READ)):
    return await asyncio.to_thread(store.status, limit)


@router.post("")
async def create_rule(body: Dict[str, Any], principal: Principal = require_permissions(_WRITE)):
    return await _save(body)


@router.put("/{rule_id}")
async def update_rule(rule_id: int, body: Dict[str, Any], principal: Principal = require_permissions(_WRITE)):
    return await _save(body, rule_id)


@router.delete("/{rule_id}")
async def delete_rule(rule_id: int, principal: Principal = require_permissions(_WRITE)):
    if not await asyncio.to_thread(store.delete_rule, rule_id):
        raise HTTPException(status_code=404, detail="Qoida topilmadi")
    return {"ok": True}
