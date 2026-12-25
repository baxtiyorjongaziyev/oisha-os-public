"""Directʼga START deb yozgan odamga bitta tasdiqlangan javob (egasi, 2026-12-25). 31-dekabr tugashi bilan oʻzi toʻxtaydi.

Matn oʻzgarmaydi va model soʻralmaydi. Suhbatni keyin sotuvchi davom ettiradi.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

UNTIL = datetime(2027, 1, 1, tzinfo=timezone(timedelta(hours=5))).timestamp()  # Toshkent
TEXT = (
    "Assalomu alaykum! START paketida nom, logotip va patent birga 22 million soʻm, davlat boji alohida. "
    "Biznesingiz nima bilan shugʻullanadi?"
)
INTEREST = "START paketini soʻradi"
_WORD = re.compile(r"[^\w@#]*(?:start|старт)[^\w@#]*", re.IGNORECASE)


def matches(text: str) -> bool:
    """Faqat shu soʻzning oʻzi: «startap», «qachon start?» yoki «@start» emas."""
    return bool(_WORD.fullmatch(text or ""))


def wanted(text: str, now: float) -> bool:
    return now < UNTIL and matches(text)
