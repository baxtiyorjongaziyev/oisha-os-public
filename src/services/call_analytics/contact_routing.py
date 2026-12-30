"""Bir nechta bitimi bor kontaktga yozilgan qoʻngʻiroq uchun bitim tanlash.

Moizvonki qoʻngʻiroqni bitimga emas, kontaktga yozadi. Mijozda ikkinchi bitim ochilgach
(takroriy xarid, alohida toʻlov yozuvi) qoʻngʻiroqlar tahlilsiz qolib ketardi.

Tanlov: ochiq bitim, u boʻlmasa sotilgan bitimlardan eng kattasi, u ham boʻlmasa yopilgani.
Faqat oxirgi 24 soatdagi qoʻngʻiroqlar olinadi: eski qoʻngʻiroqlar guruhga birdan toʻkilmaydi.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from src.services.call_analytics.helpers import _maybe_await
from src.services.call_analytics.sales_control import _int, is_real_lead

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 24 * 3600
STATUS_WON = 142
STATUS_LOST = 143
ROUTING_KEY = "_contact_routing"
PRIVATE_CATEGORIES = frozenset({"Shaxsiy", "Oila"})


def _newest(lead: Dict[str, Any]) -> Tuple[int, int]:
    return _int(lead.get("created_at")), _int(lead.get("id"))


def choose_lead(leads: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], bool]:
    """``(bitim, bir nechta ochiq bitim bormi)``. Raqamdan oʻzi ochilgan boʻsh lidlar oxirida turadi."""
    pool = [ld for ld in leads if is_real_lead(ld)] or leads
    if not pool:
        return None, False
    is_open = [ld for ld in pool if _int(ld.get("status_id")) not in (STATUS_WON, STATUS_LOST)]
    if is_open:
        return max(is_open, key=_newest), len(is_open) > 1
    won = [ld for ld in pool if _int(ld.get("status_id")) == STATUS_WON]
    return max(won or pool, key=lambda ld: (_int(ld.get("price")), *_newest(ld))), False


async def route_shared_contact_call(
    analyzer: Any, note: Dict[str, Any], linked: List[Dict[str, Any]], min_duration: int = 0,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """Qoʻngʻiroq bitimini topadi: ``(bitim, belgilangan note)`` yoki ``(None, note)``."""
    if time.time() - _int(note.get("created_at")) > WINDOW_SECONDS:
        return None, note
    duration = analyzer._extract_call_duration_seconds(note)
    if min_duration and duration and duration < min_duration:
        return None, note
    if await analyzer._is_call_processed(analyzer._extract_call_id(note, 0, "")):
        return None, note
    leads = []
    for item in linked:
        lead = await _maybe_await(analyzer.amocrm.get_lead(_int(item.get("id"))))
        if not lead:
            # Toʻliq roʻyxatsiz notoʻgʻri bitim tanlanishi mumkin: keyingi skanda qayta urinadi.
            logger.warning("[CALL] Shared contact lead unavailable, call left for the next scan")
            return None, note
        leads.append(lead)
    lead, several_open = choose_lead(leads)
    return lead, {**note, ROUTING_KEY: {"several_open": several_open}}


def dispatch_flags(note: Dict[str, Any], category: str) -> Dict[str, bool]:
    """Bitim aniq boʻlmasa maydon va etap oʻzgarmaydi; shaxsiy suhbat guruhga chiqmaydi."""
    routing = note.get(ROUTING_KEY)
    if not isinstance(routing, dict):
        return {}
    return {
        "automate": not routing.get("several_open"),
        "notify": category not in PRIVATE_CATEGORIES,
    }
