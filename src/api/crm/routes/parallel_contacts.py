"""Check a phone number before a contact is added to a deal or corrected."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api.crm.navigation import same_origin
from src.api.rbac import Permission, Principal, require_permissions
from src.services.core.crm.parallel import contact_lookup, runtime
from src.services.core.crm.parallel.contact_schema import MAX_ID, clean_phone
from src.services.core.crm.parallel.remote import RemoteUnavailable
from src.services.core.crm.seller_field import SELLER_FIELD_ID

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class PhoneQuestion(BaseModel):
    """In the body: request addresses are written to access logs."""
    model_config = ConfigDict(extra="forbid")
    phone: str = Field(max_length=40)
    contact_id: int | None = Field(default=None, gt=0, le=MAX_ID)  # the contact being corrected


@router.post("/leads/{lead_id}/contact-check")
async def contact_check(lead_id: int, body: PhoneQuestion, request: Request,
                        principal: Principal = require_permissions(Permission.LEAD_WRITE)):
    same_origin(request)
    store = await runtime.get_store()
    lead = await runtime.owned_lead(store, lead_id, principal)
    try:
        phone = clean_phone(body.phone)
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=_HEADERS) from exc
    enum = runtime.seller_scope(principal)
    scope = None if enum is None else (SELLER_FIELD_ID, enum)
    try:
        found = await contact_lookup.check(store, runtime.get_remote(), lead, phone, scope, body.contact_id)
    except RemoteUnavailable as exc:
        raise HTTPException(503, "Raqamni amoCRMʼda tekshirib boʻlmadi. Keyinroq qayta urinib koʻring.",
                            headers=_HEADERS) from exc
    # The deal or the seller's access may have changed during the live search.
    await runtime.owned_lead(store, lead_id, principal)
    if runtime.seller_scope(principal) != enum:
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=_HEADERS)
    return JSONResponse({**found, "phone": phone}, headers=_HEADERS)
