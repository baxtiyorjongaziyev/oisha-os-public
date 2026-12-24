"""Permit only the server-side website credential to use fixed storage actions."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from src.api.rbac import Permission, Principal, Role, require_permissions
from src.services.core import website_storage

router = APIRouter()
_MAX_BYTES = 128 * 1024


def _authorize(principal: Principal) -> None:
    owner_key = principal.role == Role.OWNER and principal.subject == "api-secret"
    scoped_service = (
        principal.role == Role.SERVICE
        and principal.subject == "jonbranding-web"
    )
    if principal.auth_type != "bearer" or not (owner_key or scoped_service):
        raise HTTPException(403, "Forbidden")


async def _payload(request: Request) -> tuple[str, list]:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "JSON required")
    raw = bytearray()
    async for block in request.stream():
        if len(raw) + len(block) > _MAX_BYTES:
            raise HTTPException(413, "Request too large")
        raw.extend(block)
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid request") from None
    if not isinstance(obj, dict) or set(obj) != {"action", "args"}:
        raise HTTPException(400, "Invalid request")
    if not isinstance(obj["action"], str) or not isinstance(obj["args"], list):
        raise HTTPException(400, "Invalid request")
    return obj["action"], obj["args"]


@router.post("/api/website/storage", include_in_schema=False)
async def website_request(
    request: Request, principal: Principal = require_permissions(Permission.WEBSITE_STORAGE),
) -> JSONResponse:
    _authorize(principal)
    action, args = await _payload(request)
    try:
        result = await asyncio.to_thread(website_storage.run, action, args)
    except ValueError:
        raise HTTPException(400, "Invalid operation") from None
    except RuntimeError:
        raise HTTPException(503, "Storage unavailable") from None
    return JSONResponse(result, headers={"Cache-Control": "no-store, private"})
