"""Editable amoCRM custom fields of a deal: one canonical value per field.

The card, the queued patch, the conflict check and the readback all compare the
same canonical form, and an empty field is always ``None``:

select -> enum ID, multiselect -> sorted enum IDs, text and textarea -> trimmed
text, numeric -> plain decimal text, date -> ``YYYY-MM-DD`` in Tashkent,
checkbox -> ``True``.
"""
from __future__ import annotations

import re
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from ..seller_field import SELLER_FIELD_ID

# Only these fields may be written. Left read-only on purpose: ad tracking, links,
# "Meta Lead ID" (deduplication key) and "Oisha javobi" (a bot sends it to the client).
EDITABLE = {
    1034663: "select", 1034667: "select", 1034669: "select", 1034673: "select",
    1034683: "select", 1037937: "text", 1427493: "textarea", 1427499: "select",
    1545967: "date", 1545969: "numeric", 1551693: "select", 1551697: "select",
    1551701: "text", 1552241: "multiselect", 1552243: "textarea", 1552245: "select",
    1552247: "date", 1552249: "select", 1552251: "select", 1552255: "text",
    SELLER_FIELD_ID: "select",
}
CHOICES = {"select", "multiselect"}
TEXT_LIMITS = {"text": 256, "textarea": 5000}
_TASHKENT = 5 * 3600
# Two decimals at most: "500.000" means five hundred thousand here, never 500.
_NUMBER = re.compile(r"\d{1,15}(\.\d{1,2})?")


def _number(value) -> str | None:
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _text(value) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    return str(value).replace("\r\n", "\n").strip() or None


def _values(lead: dict, field_id: int) -> list[dict]:
    fields = lead.get("custom_fields_values")
    for field in fields if isinstance(fields, list) else []:
        if isinstance(field, dict) and field.get("field_id") == field_id:
            values = field.get("values")
            return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []
    return []


def current(lead: dict, field_id: int) -> Any:
    """The canonical value amoCRM holds now."""
    kind, values = EDITABLE[field_id], _values(lead, field_id)
    if not values:
        return None
    if kind in CHOICES:
        enums = sorted({v["enum_id"] for v in values if type(v.get("enum_id")) is int})
        if kind == "multiselect":
            return enums or None
        return enums[0] if enums else None
    value = values[0].get("value")
    if kind == "checkbox":
        return True if value in (True, 1, "1") else None
    if kind == "numeric":
        return _number(value)
    if kind == "date":
        if type(value) is not int:
            return _text(value)
        return time.strftime("%Y-%m-%d", time.gmtime(value + _TASHKENT))
    return _text(value)


def _choice(value, allowed) -> int:
    if type(value) is not int or value not in allowed:
        raise ValueError("Unknown option")
    return value


def wanted(field_id: int, value: Any, allowed=None) -> Any:
    """Validate a requested value and return it in canonical form."""
    kind = EDITABLE[field_id]
    if value is None:
        return None
    if kind == "select":
        return _choice(value, {value} if allowed is None else allowed)
    if kind == "multiselect":
        if not isinstance(value, list):
            raise ValueError("A list of options is required")
        return sorted({_choice(v, value if allowed is None else allowed) for v in value}) or None
    if kind == "checkbox":
        if value is not True:
            raise ValueError("Send true or null")
        return True
    if not isinstance(value, str):
        raise ValueError("Text is required")
    text = _text(value)
    if text is None:
        return None
    if kind == "numeric":
        if not _NUMBER.fullmatch(text):
            raise ValueError("Invalid number")
        return _number(text)
    if kind == "date":
        if date.fromisoformat(text).isoformat() != text:
            raise ValueError("Invalid date")
        return text
    if len(text) > TEXT_LIMITS[kind]:
        raise ValueError("Text is too long")
    return text


def check(changes: dict, definitions, lead: dict) -> None:
    """Reject unlisted fields, options amoCRM does not have and malformed values."""
    known = {item["id"]: item for item in definitions or []}
    for key, value in changes.items():
        field_id = int(key)
        definition = known.get(field_id)
        if field_id not in EDITABLE or not definition or definition["type"] != EDITABLE[field_id]:
            raise ValueError("Field is read only")
        allowed = {option["id"] for option in definition["options"]}
        if EDITABLE[field_id] == "multiselect":
            # An option deleted in amoCRM may stay next to a newly added one.
            allowed.update(current(lead, field_id) or [])
        wanted(field_id, value, allowed)


def snapshot(lead: dict, changes: dict) -> dict[str, Any]:
    return {key: current(lead, int(key)) for key in changes}


def matches(lead: dict, changes: dict) -> bool:
    return all(current(lead, int(key)) == wanted(int(key), value) for key, value in changes.items())


def sets_seller(patch: dict) -> bool:
    return str(SELLER_FIELD_ID) in (patch.get("custom_fields") or {})


def _payload_values(kind: str, value: Any) -> list[dict] | None:
    if value is None:
        # amoCRM clears a field only through a null list, never an empty value.
        return [{"value": False}] if kind == "checkbox" else None
    if kind in CHOICES:
        return [{"enum_id": enum} for enum in (value if isinstance(value, list) else [value])]
    return [{"value": value + "T00:00:00+05:00" if kind == "date" else value}]


def to_remote(patch: dict) -> dict:
    """Translate a stored patch into the amoCRM request. Unlisted fields stay untouched."""
    if "custom_fields" not in patch:
        return patch
    body = {key: value for key, value in patch.items() if key != "custom_fields"}
    body["custom_fields_values"] = [
        {"field_id": int(key),
         "values": _payload_values(EDITABLE[int(key)], wanted(int(key), value))}
        for key, value in patch["custom_fields"].items()]
    return body


def definition(row: Any) -> dict | None:
    """Keep only what the card needs from an amoCRM field definition."""
    if not isinstance(row, dict) or row.get("type") != EDITABLE.get(row.get("id")):
        return None
    enums = sorted((e for e in row.get("enums") or [] if isinstance(e, dict)),
                   key=lambda e: e.get("sort") or 0)
    return {"id": row["id"], "name": str(row.get("name") or ""), "type": row["type"],
            "options": [{"id": e["id"], "name": str(e.get("value") or "")}
                        for e in enums if type(e.get("id")) is int]}
