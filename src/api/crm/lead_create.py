"""Opens a new client as an amoCRM deal from the sales board.

All sellers share one paid amoCRM user, so "Responsible" does not show the owner. The owner is
the "Sotuvchi" select field: each Oisha account maps to one option
(`OISHA_CRM_SELLER_ENUM_MAP_JSON`, for example `{"<subject>": 1390509}`, closed when missing).
"""
from __future__ import annotations

import re

from fastapi import HTTPException
from pydantic import BaseModel, Field

from src.api.rbac import Principal
from src.api.routes.state import api_state
from src.services.core.crm.amocrm.phone_format import (
    has_phone_syntax,
    normalize_amocrm_phone,
)
from src.services.core.crm.amocrm_pipeline_config import (
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
)
from src.services.core.crm.seller_field import (
    lead_seller_enum,
    seller_enum,
    seller_field_payload,
)

_NON_DIGIT = re.compile(r"\D")


class NewLead(BaseModel):
    name: str = Field(max_length=120)
    phone: str = Field(max_length=25)
    confirm_separate: bool = Field(default=False, strict=True)
    note: str = Field(default="", max_length=1000)


def _amocrm():
    amocrm = api_state.amocrm_instance
    if amocrm is None and api_state.db_instance:
        from src.api.routes.amocrm_integration import _get_amocrm_instance

        amocrm = _get_amocrm_instance()
    if amocrm is None:
        raise HTTPException(status_code=503, detail="amoCRM ulanmagan")
    return amocrm


def _who(principal: Principal) -> str:
    return f"[Oddiy CRM, {principal.role.value} {principal.subject}]"


def normalize_lead_phone(raw: str) -> str:
    # Never turn a note, an extension or multiple numbers into one phone.
    if not has_phone_syntax(raw):
        raise HTTPException(status_code=422, detail="Telefon raqamini tekshiring")
    phone = normalize_amocrm_phone(raw)
    digits = _NON_DIGIT.sub("", phone)
    if not 9 <= len(digits) <= 15:
        raise HTTPException(status_code=422, detail="Telefon raqam notoʻgʻri")
    return phone if phone.startswith("+") else digits


async def _owned_sales_lead(amocrm, lead_id: int, principal: Principal, *, expected=None) -> None:
    owner = seller_enum(principal)
    if expected is not None and owner != expected:
        raise HTTPException(403)
    lead = await amocrm.get_lead(lead_id)
    if (
        seller_enum(principal) != owner or not lead or lead.get("is_deleted")
        or type(lead.get("id")) is not int or lead["id"] != lead_id
        or lead.get("pipeline_id") != SALES_PIPELINE_ID
        or (owner is not None and lead_seller_enum(lead) != owner)
    ):
        raise HTTPException(status_code=404, detail="Mijoz topilmadi")


async def create_lead(body: NewLead, principal: Principal):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Ismni yozing")
    phone = normalize_lead_phone(body.phone)
    # A conditional warning reveals contact existence. Require the same scope as phone-check.
    owner = seller_enum(principal)
    from src.api.crm.phone_check import needs_confirmation
    from src.services.core.crm.parallel import runtime
    from src.services.core.crm.parallel.intake import (
        ManualIntakeReplay,
        ManualIntakeUnverified,
    )
    from src.services.core.crm.parallel.manual import add_note
    if body.confirm_separate and runtime.writable():
        # Confirmation can override a visible match, never a storage refusal.
        store = await runtime.get_store()
        await store.meta("sync")
    warning = not body.confirm_separate and await needs_confirmation(principal, owner, phone)
    if seller_enum(principal) != owner:
        raise HTTPException(403, "CRM ruxsati oʻzgardi.")
    if warning:
        raise HTTPException(409, "Raqamni qayta tekshiring va alohida kontakt ochishni tasdiqlang.")
    custom_fields = seller_field_payload(owner) if owner is not None else None
    amocrm = _amocrm()
    try:
        lead_id = await amocrm.create_lead(
            name=name,
            phone=phone,
            pipeline_id=SALES_PIPELINE_ID,
            status_id=SALES_NEW_STATUS_ID,
            custom_fields=custom_fields,
            separate_contact=True,
        )
    except ManualIntakeUnverified as exc:
        raise HTTPException(409, "Bitim tasdiqlanmadi. Qayta yubormang. Natijani tekshiring.") from exc
    except ManualIntakeReplay as exc:
        raise HTTPException(409, "Ariza avval qabul qilingan. Natijani tekshiring.") from exc
    if type(lead_id) is not int or lead_id <= 0:
        raise HTTPException(502, "Bitim tasdiqlanmadi. Qayta yuborishdan oldin tekshiring.")
    text = f"{_who(principal)} Yangi mijoz qoʻshildi."
    if body.note.strip():
        text += f"\n{body.note.strip()}"
    try:
        if owner is not None:
            await _owned_sales_lead(amocrm, lead_id, principal, expected=owner)
        note_saved = await add_note(amocrm, lead_id, text)
        if owner is not None:
            await _owned_sales_lead(amocrm, lead_id, principal, expected=owner)
    except HTTPException as exc:
        raise HTTPException(exc.status_code, "Ariza qabul qilindi. Qayta yuborishdan oldin tekshiring.") from None
    except Exception as exc:
        raise HTTPException(409, "Ruxsatni tekshirib boʻlmadi. Arizani qayta yubormang.") from exc
    return {"ok": True, "lead_id": lead_id, "note_saved": note_saved}
