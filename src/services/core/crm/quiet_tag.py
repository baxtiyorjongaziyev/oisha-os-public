"""«Tinch qoʻyilsin» belgisi: egasi tegmaslikni soʻragan mijozlar.

amoCRM kartasida shu belgi boʻlsa, Oisha sotuvchiga eslatmaydi, vazifa ochmaydi va kartani
guruhga tashlamaydi. Belgi olib tashlansa, qoidalar yana odatdagidek ishlaydi.
"""
from __future__ import annotations

import re
from typing import Any, Dict

QUIET_TAG = "Tinch qoʻyilsin"
_APOSTROPHES = re.compile(r"['`´ʻʼ‘’]")


def _norm(text: Any) -> str:
    """Belgini kim qanday tutuq bilan yozsa ham bir xil oʻqiladi."""
    plain = _APOSTROPHES.sub("", str(text or "").casefold()).replace("ö", "o")
    return " ".join(plain.split())


def is_quiet_lead(lead: Dict[str, Any]) -> bool:
    tags = (lead.get("_embedded") or {}).get("tags") or []
    return any(_norm(tag.get("name")) == _norm(QUIET_TAG) for tag in tags)
