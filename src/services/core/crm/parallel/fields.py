"""Lead custom fields from the mirrored amoCRM payload, shaped for the card.

amoCRM already sends each field's name with its values (``custom_fields_values``),
and the mirror keeps the whole payload, so no extra request is needed. This
module only reads that payload; it never writes to amoCRM or the mirror.
"""
from __future__ import annotations

import time
from typing import Any

from src.services.core.crm.seller_field import SELLER_FIELD_ID

from .custom_fields import CHOICES, EDITABLE, current

# Ad and analytics tracking fields: kept, but listed apart from the sales facts.
_TRACKING_PREFIXES = ("utm", "_ym", "roistat", "gclid", "fbclid", "yclid", "referrer",
                      "from", "openstat", "gclientid")
_TRACKING_NAMES = {"meta lead id", "meta form id", "meta ad id", "meta campaign id",
                   "meta adset id", "lead id"}


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return "Ha" if value else "Yoʻq"
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip()):
        return str(value).strip()
    return None


_DATE_TYPES = {"date", "birthday"}
_DATETIME_TYPES = {"date_time"}
_TASHKENT = 5 * 3600


def _date(value: Any, with_time: bool) -> str | None:
    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return _text(value)
    if isinstance(value, bool) or stamp <= 0:
        return None
    pattern = "%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y"
    return time.strftime(pattern, time.gmtime(stamp + _TASHKENT))


def _values(field: dict) -> str | None:
    kind = str(field.get("field_type") or "")
    parts = []
    for item in field.get("values") or []:
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        if kind in _DATE_TYPES or kind in _DATETIME_TYPES:
            text = _date(value, kind in _DATETIME_TYPES)
        else:
            text = _text(value)
        if text:
            parts.append(text)
    return ", ".join(parts) or None


def _is_tracking(field: dict) -> bool:
    code = str(field.get("field_code") or "").lower()
    name = str(field.get("field_name") or "").strip().lower()
    return (code.startswith(_TRACKING_PREFIXES) or name.startswith(_TRACKING_PREFIXES)
            or name in _TRACKING_NAMES)


def _editor(lead: dict, item: dict) -> dict[str, Any]:
    value = current(lead, item["id"])
    options = list(item["options"])
    if item["type"] in CHOICES:
        # An option deleted in amoCRM must stay visible, or saving would drop it silently.
        known = {option["id"] for option in options}
        for field in lead.get("custom_fields_values") or []:
            if isinstance(field, dict) and field.get("field_id") == item["id"]:
                options += [{"id": v["enum_id"], "name": str(v.get("value") or v["enum_id"])}
                            for v in field.get("values") or [] if isinstance(v, dict)
                            and type(v.get("enum_id")) is int and v["enum_id"] not in known]
    return {"type": item["type"], "current": value, "options": options}


def lead_fields(lead: dict, definitions=(), *, manager=False) -> dict[str, list[dict[str, Any]]]:
    """``{"main": [...], "tracking": [...]}``. Editable fields come first, also when empty.

    Only a manager may move a deal to another seller, so "Sotuvchi" is read only for sellers.
    """
    editable = {item["id"]: item for item in definitions or ()
                if EDITABLE.get(item["id"]) == item["type"]
                and (manager or item["id"] != SELLER_FIELD_ID)}
    shown = {field.get("field_id"): _values(field) for field in lead.get("custom_fields_values") or []
             if isinstance(field, dict)} if editable else {}
    main: list[dict[str, Any]] = [
        {"id": key, "name": item["name"], "value": shown.get(key) or "", "edit": _editor(lead, item)}
        for key, item in editable.items()]
    tracking: list[dict[str, Any]] = []
    for field in lead.get("custom_fields_values") or []:
        if not isinstance(field, dict) or field.get("field_id") in editable:
            continue
        name = _text(field.get("field_name"))
        value = _values(field)
        if not name or not value:
            continue
        row = {"id": field.get("field_id"), "name": name, "value": value}
        (tracking if _is_tracking(field) else main).append(row)
    return {"main": main, "tracking": tracking}


def seller_name(lead: dict) -> str | None:
    """The "Sotuvchi" field's value, or None when it is empty."""
    fields = lead.get("custom_fields_values")
    if not isinstance(fields, list):
        return None
    matches = [field for field in fields
               if isinstance(field, dict) and field.get("field_id") == SELLER_FIELD_ID]
    if len(matches) != 1:
        return None
    values = matches[0].get("values")
    if not isinstance(values, list) or len(values) != 1:
        return None
    return _values(matches[0])
