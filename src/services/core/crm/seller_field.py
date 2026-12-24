"""Sotuvchi egaligi amoCRM "Sotuvchi" (select) maydoni orqali.

Hamma sotuvchi bitta pullik amoCRM userʼda ishlaydi, shuning uchun
"Ответственный" egani koʼrsatmaydi. Har bir Oisha akkaunti oʼz enum qiymatiga
bogʼlanadi: `OISHA_CRM_SELLER_ENUM_MAP_JSON`, masalan `{"<subject>": 1390509}`.
Xato yoki takroriy xarita fail-closed: sotuvchi hech narsani koʼrmaydi.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional

from fastapi import HTTPException

from src.api.rbac import Permission, Principal, Role, has_permission

logger = logging.getLogger(__name__)

# Live amoCRMʼda tekshirilgan (2026-11-30): Sigmon / Tetamura / Omeganzerin.
DEFAULT_SELLER_FIELD_ID = 1559389


def _field_id() -> int:
    raw = os.getenv("OISHA_CRM_SELLER_FIELD_ID", "")
    try:
        value = int(raw) if raw else DEFAULT_SELLER_FIELD_ID
    except ValueError:
        logger.error("[seller-field] OISHA_CRM_SELLER_FIELD_ID notoʻgʻri: %r", raw)
        return DEFAULT_SELLER_FIELD_ID
    return value if value > 0 else DEFAULT_SELLER_FIELD_ID


SELLER_FIELD_ID = _field_id()


def _unmapped() -> HTTPException:
    return HTTPException(403, "Sotuvchi akkaunti amoCRMʼdagi «Sotuvchi» qiymatiga bogʻlanmagan")


def seller_enum(principal: Principal) -> Optional[int]:
    """Sotuvchining "Sotuvchi" enum ID si; hammani koʻradiganlar uchun None."""
    if has_permission(principal, Permission.LEAD_READ_ALL):
        return None
    if principal.role != Role.SELLER:
        raise HTTPException(403, "CRM ruxsati yoʻq")
    try:
        mapping = json.loads(os.getenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", "{}"))
        if not isinstance(mapping, dict):
            raise ValueError("not a dict")
        value = mapping.get(principal.subject)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("unmapped")
        if sum(1 for v in mapping.values() if v == value) > 1:
            logger.error("[seller-field] enum %s bir nechta akkauntga berilgan", value)
            raise ValueError("duplicate")
        return value
    except (ValueError, TypeError, AttributeError):
        raise _unmapped()


def is_mapped_seller(user_id: int) -> bool:
    """Telegram orqali kira oladigan sotuvchi: faol jamoa roʼyxatida ham, xaritada ham bor."""
    from src.services.core.crm.team_roster import get_active_staff

    if not any(m.tg_user_id == int(user_id) and m.role == "seller" for m in get_active_staff()):
        return False
    try:
        seller_enum(Principal(subject=str(user_id), role=Role.SELLER, auth_type="session"))
    except HTTPException:
        return False
    return True


def lead_seller_enum(lead: Dict[str, Any]) -> Optional[int]:
    fields = lead.get("custom_fields_values")
    if not isinstance(fields, list) or any(
        not isinstance(field, dict) or type(field.get("field_id")) is not int
        for field in fields
    ):
        return None
    matches = [field for field in fields if field["field_id"] == SELLER_FIELD_ID]
    if len(matches) != 1:
        return None
    values = matches[0].get("values")
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        return None
    enum = values[0].get("enum_id")
    return enum if type(enum) is int and 0 < enum < 2**63 else None


def seller_field_payload(enum_id: int) -> list:
    return [{"field_id": SELLER_FIELD_ID, "values": [{"enum_id": enum_id}]}]
