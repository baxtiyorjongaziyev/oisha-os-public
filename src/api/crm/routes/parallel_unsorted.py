"""Accept or decline an incoming amoCRM request. Only staff who may see every lead."""
from __future__ import annotations

import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from src.api.crm.navigation import same_origin
from src.api.rbac import Permission, Principal, has_permission, require_permissions
from src.services.core.crm.parallel import runtime, unsorted, write_scope
from src.services.core.crm.parallel.journal import public_operation
from src.services.core.crm.parallel.read_guard import ReadsBlocked

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_ACCESS = (Permission.LEAD_READ_ALL, Permission.LEAD_WRITE)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    action: Literal["accept", "decline"]
    # The browser sends this only after the operator confirms the dialog.
    confirmed: Literal[True]


def visible(principal):
    """A new request has no "Sotuvchi" yet, so a seller's own-leads scope never includes it."""
    return has_permission(principal, Permission.LEAD_READ_ALL) and runtime.seller_scope(principal) is None


async def snapshot(store, principal, pipeline_id, query):
    if pipeline_id is None or not visible(principal):
        return None
    result = await unsorted.board(store, pipeline_id, query)
    if result:
        result["can_act"] = runtime.writable() and has_permission(principal, Permission.LEAD_WRITE)
    return result


def _journal(principal):
    if not visible(principal):
        raise HTTPException(403, "Bu arizalarni faqat rahbar koʻradi", headers=_HEADERS)
    return write_scope.journal(principal, None)


@router.post("/unsorted/{uid}", status_code=202)
async def decide(body: Decision, request: Request, uid: str = Path(pattern="^" + unsorted.UID + "$"),
                 principal: Principal = require_permissions(*_ACCESS)):
    same_origin(request)
    journal = _journal(principal)
    if not runtime.writable():
        raise HTTPException(409, "Tahrirlash hali yoqilmagan")
    store = await runtime.get_store()
    request_id = str(body.request_id)
    existing = await store.operation(request_id, **journal)
    if existing:
        previous = json.loads(existing["patch"]).get("unsorted") or {}
        if (existing["actor"] != principal.subject or previous.get("uid") != uid
                or previous.get("action") != body.action):
            raise HTTPException(409, "Request ID conflict")
        return public_operation(existing)
    item = await unsorted.find(store, uid)
    if item is None:
        raise HTTPException(404, "Ariza topilmadi. U amoCRMʼda koʻrib chiqilgan boʻlishi mumkin.")
    inbox, target = unsorted.stages(await store.get("pipelines", item["pipeline_id"]))
    if item["lead_id"] is None or not inbox or not target:
        raise HTTPException(409, "Bu arizani Oishadan koʻrib chiqib boʻlmaydi. amoCRMʼda oching.")
    decision = {"uid": uid, "action": body.action, "pipeline_id": item["pipeline_id"],
                "inbox_id": inbox["id"], "status_id": target["id"]}
    try:
        operation = await store.enqueue(request_id, item["lead_id"], principal.subject, {},
                                        {"unsorted": decision}, actor_scope=journal["actor_scope"])
    except ReadsBlocked:
        raise
    except Exception as exc:
        raise HTTPException(409, "Bu arizada kutilayotgan oʻzgarish bor") from exc
    runtime.wake()
    return public_operation(operation)


@router.get("/unsorted/operations/{operation_id}")
async def progress(operation_id: UUID, principal: Principal = require_permissions(*_ACCESS)):
    store = await runtime.get_store()
    operation = await store.operation(str(operation_id), **_journal(principal))
    if operation is None or not unsorted.is_decision(operation):
        raise HTTPException(404, headers=_HEADERS)
    return JSONResponse(public_operation(operation), headers=_HEADERS)
