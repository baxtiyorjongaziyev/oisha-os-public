"""Client chats inside the deal card. A seller reads only chats of their own deals."""
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.api import security
from src.api.rbac import Permission, Principal, require_any_permission
from src.services.core.crm.parallel import chats, runtime
from src.services.core.crm.tg_amo_bridge import runtime as bridge

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_READ = require_any_permission(Permission.LEAD_READ_ALL, Permission.LEAD_READ_ASSIGNED)
_FAILED = "Yozishmani amoCRMʼdan olib boʻlmadi. Keyinroq qayta oching."


async def _dialogs(lead_id, principal):
    """The deal is re-read from amoCRM: a deal given to another seller must hide its chats at once."""
    await runtime.owned_lead(await runtime.get_store(), lead_id, principal)
    remote = runtime.get_remote()
    try:
        lead = await remote.lead(lead_id)
        if lead.get("is_deleted") or not runtime.visible_to(lead, runtime.seller_scope(principal)):
            raise HTTPException(404, "Bitim topilmadi", headers=_HEADERS)
        return remote, *await chats.linked(remote, lead)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, _FAILED, headers=_HEADERS) from exc


def _same_access(request, principal):
    if security.authorize_connection(request) != principal:
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=_HEADERS)


@router.get("/leads/{lead_id}/chats")
async def lead_chats(lead_id: int, request: Request, principal: Principal = _READ):
    remote, dialogs, unclear = await _dialogs(lead_id, principal)
    result = await chats.read_all(remote, bridge.get_amojo(), dialogs)
    _same_access(request, principal)
    return JSONResponse({"chats": result, "unclear": unclear + max(0, len(dialogs) - chats.MAX_CHATS)},
                        headers=_HEADERS)


@router.get("/leads/{lead_id}/chats/{chat_id}")
async def older_messages(lead_id: int, chat_id: str, request: Request,
                         page: int = Query(2, ge=1, le=chats.MAX_PAGE), principal: Principal = _READ):
    remote, dialogs, _ = await _dialogs(lead_id, principal)
    dialog = next((d for d in dialogs if d.chat == chat_id), None)
    if dialog is None:
        raise HTTPException(404, "Suhbat topilmadi", headers=_HEADERS)
    result = await chats.read(remote, bridge.get_amojo(), dialog, page)
    _same_access(request, principal)
    return JSONResponse(result, headers=_HEADERS)
