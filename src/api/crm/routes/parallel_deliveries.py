"""On-demand, manager-only comparison of active local Meta delivery records."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from src.api import security
from src.api.rbac import (
    Permission,
    Principal,
    Role,
    has_permission,
    require_permissions,
)
from src.services.core.crm.parallel import delivery_links, runtime

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_ACCESS = (Permission.LEAD_READ_ALL, Permission.USERS_MANAGE_LIMITED)


def allowed(principal):
    return (principal.role in (Role.OWNER, Role.ADMIN)
            and all(has_permission(principal, permission) for permission in _ACCESS)
            and runtime.seller_scope(principal) is None)


@router.get("/meta-deliveries")
async def compare(request: Request, principal: Principal = require_permissions(*_ACCESS)):
    if not allowed(principal):
        raise HTTPException(403, "Manager access required", headers=_HEADERS)
    if not runtime.enabled():
        raise HTTPException(503, "Delivery comparison unavailable", headers=_HEADERS)
    try:
        totals = await delivery_links.compare(await runtime.get_store())
    except Exception as exc:
        raise HTTPException(503, "Delivery comparison unavailable", headers=_HEADERS) from exc
    if security.authorize_connection(request) != principal or not allowed(principal):
        raise HTTPException(403, "Manager access changed", headers=_HEADERS)
    return JSONResponse(totals, headers=_HEADERS)
