"""Manager-only review of task references, separate from seller follow-up."""
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.api import security
from src.api.rbac import (
    Permission,
    Principal,
    Role,
    has_permission,
    require_permissions,
)
from src.services.core.crm.parallel import runtime, task_links

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_ACCESS = (Permission.LEAD_READ_ALL, Permission.USERS_MANAGE_LIMITED)


def allowed(principal):
    return (principal.role in (Role.OWNER, Role.ADMIN)
            and all(has_permission(principal, permission) for permission in _ACCESS)
            and runtime.seller_scope(principal) is None)


@router.get("/task-links")
async def task_review(request: Request, category: task_links.Category = "all",
                      offset: int = Query(0, ge=0, le=2**63-1),
                      principal: Principal = require_permissions(*_ACCESS)):
    if not allowed(principal):
        raise HTTPException(403, "Manager access required", headers=_HEADERS)
    if not runtime.enabled():
        raise HTTPException(503, "Task review unavailable", headers=_HEADERS)
    try:
        result = await task_links.page(await runtime.get_store(), category, offset)
    except Exception as exc:
        raise HTTPException(503, "Task review unavailable", headers=_HEADERS) from exc
    if security.authorize_connection(request) != principal or not allowed(principal):
        raise HTTPException(403, "Manager access changed", headers=_HEADERS)
    return JSONResponse(result, headers=_HEADERS)
