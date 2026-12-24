"""Fail closed on unresolved or example data in automated notifications."""
from __future__ import annotations

import re
from html import unescape
from typing import Optional

_WORD_APOSTROPHE = re.compile(r"(?<=[^\W\d_])[\u2018\u2019\u02bb\u02bc`'](?=[^\W\d_])", re.UNICODE)

DEMO_TASK_PATTERNS = (
    re.compile(r"\bbuyurtmachi a\b"),
    re.compile(r"\bdastur xatolarini tuzatish\b"),
    re.compile(r"\bsotuvchilar uchun qo\u02bc?llanma\b"),
)


def _normalize_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = unescape(re.sub(r"<[^>]*>", "", value)).casefold()
    cleaned = _WORD_APOSTROPHE.sub("\u02bc", cleaned)
    return " ".join(cleaned.split())


def is_demo_task(title: object, description: Optional[object] = None) -> bool:
    """Return True when title or description matches known stale demo tasks."""
    combined = " ".join(
        part for part in (_normalize_text(title), _normalize_text(description)) if part
    )
    if not combined:
        return False
    return any(pattern.search(combined) for pattern in DEMO_TASK_PATTERNS)


def notification_is_publishable(value: object) -> bool:
    """Inspect visible text, allowing record IDs only inside link targets."""
    if not isinstance(value, str) or not value.strip():
        return False
    text = _normalize_text(value)
    if not text:
        return False
    blocked = (
        "noma\u02bclum",
        "nomalum",
        "mas\u02bcul aniqlansin",
        "mas\u02bcul belgilanmagan",
        "loyiha #",
        "ðÿ",
        "â€",
        "\ufffd",
    )
    if any(token in text for token in blocked) or is_demo_task(text):
        return False
    return not re.search(r"\brec[a-z0-9]{10,}\b", text)
