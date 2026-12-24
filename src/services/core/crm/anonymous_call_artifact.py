"""Recognize only explicit native telephony anonymous-call placeholder cards."""
from __future__ import annotations

import re

from .amocrm.phone_format import has_phone_syntax

_ANONYMOUS = re.compile(
    r"call\s+(?:to|from)\s+(?:номер\s+не\s+определ[её]н|number\s+unknown|unknown\s+number)"
    r"\s*\((?:answered|not\s+answered|unanswered|missed|no\s+answer)\)",
    re.IGNORECASE,
)
_DIGITAL = re.compile(r"\b(?:instagram|инстаграм|telegram|телеграм|whatsapp|facebook\s+lead\s+ads|meta\s+lead)\b",
                      re.IGNORECASE)


def is_anonymous_call_artifact(lead: dict) -> bool:
    """Exclude the explicit unknown remote-number title, not ordinary phone-less leads.

    An explicit digital acquisition tag or actual number in the lead PHONE field
    overrides the placeholder: it may have been qualified since creation.
    """
    title = " ".join(str(lead.get("name") or "").split())
    if not _ANONYMOUS.fullmatch(title):
        return False
    embedded = lead.get("_embedded") or {}
    origins = [lead.get("source_name"), *[tag.get("name") for tag in embedded.get("tags") or []]]
    if any(_DIGITAL.search(str(origin or "")) for origin in origins):
        return False
    for field in lead.get("custom_fields_values") or []:
        if field.get("field_code") == "PHONE":
            for entry in field.get("values") or []:
                value = entry.get("value")
                if has_phone_syntax(value) and 9 <= len(re.sub(r"\D", "", str(value))) <= 15:
                    return False
    return True
