"""“Mening vazifalarim”: open tasks of the deals this person may see."""
import asyncio

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.api import security
from src.api.rbac import Permission, Principal, has_permission, require_any_permission
from src.services.core.crm.parallel import assignment_review, my_tasks, runtime
from src.services.core.crm.parallel.read_guard import ReadsBlocked
from src.services.core.crm.seller_field import SELLER_FIELD_ID

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_RAIL = '<a class="rail-item" href="/api/crm/parallel/tasks">'
_CONSOLE = ' active" href="/api/crm/parallel/console" aria-current="page"'


def dress(page):
    """The shared console template, opened on the task list."""
    for old, new in (
        ('<body data-view="board">', '<body data-view="tasks">'),
        (_CONSOLE, '" href="/api/crm/parallel/console"'),
        (_RAIL, '<a class="rail-item active" aria-current="page" href="/api/crm/parallel/tasks">'),
        ("<div><h1>Sotuv doskasi</h1><p>Mijozlar, suhbatlar va keyingi qadamlar bir joyda.</p></div>",
         "<div><h1>Mening vazifalarim</h1></div>"),
        ("<title>Oisha CRM</title>", "<title>Oisha CRM — Vazifalar</title>"),
    ):
        page = page.replace(old, new)
    return page


@router.get("/my-tasks")
async def list_tasks(request: Request, group: my_tasks.Group = "overdue",
                     offset: int = Query(0, ge=0, le=100000),
                     seller: int | None = Query(None, gt=0, le=2**63-1),
                     principal: Principal = require_any_permission(
                         Permission.LEAD_READ_ALL, Permission.LEAD_READ_ASSIGNED)):
    own = runtime.seller_scope(principal)
    manager = own is None and has_permission(principal, Permission.USERS_MANAGE_LIMITED)
    if seller is not None and not manager:
        raise HTTPException(403, "Manager access required", headers=_HEADERS)
    enum = own if own is not None else seller
    store = await runtime.get_store()
    try:
        result = await my_tasks.page(store, None if enum is None else (SELLER_FIELD_ID, enum),
                                     group, offset, with_seller=own is None)
    except ReadsBlocked:
        raise
    except Exception as exc:
        raise HTTPException(503, "Vazifalarni yuklab boʻlmadi", headers=_HEADERS) from exc
    if manager:
        names = await asyncio.to_thread(assignment_review.active_seller_names) or {}
        result["sellers"] = [{"id": key, "name": name or f"#{key}"} for key, name in names.items()]
    # The rows were read with the old scope: a seller remapped meanwhile must not get them.
    if security.authorize_connection(request) != principal or runtime.seller_scope(principal) != own:
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=_HEADERS)
    return JSONResponse(result, headers=_HEADERS)
