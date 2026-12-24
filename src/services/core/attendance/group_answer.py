"""Guruhda Oishadan davomat soʻralganda javobga asos boʻladigan fakt bloki.

Toʻliq roʻyxat faqat rahbarga beriladi (``/davomat`` bilan bir xil qoida), boshqalarga faqat
oʻz belgisi. Javob guruhda hammaga koʻrinadi, shuning uchun kasallik sababi yozilmaydi.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Optional

from src.services.core.attendance import bot_flow
from src.services.core.attendance.presence_words import plain

logger = logging.getLogger("AttendanceGroupAnswer")

_CAME = r"kel(?:di|gan|ma|yap)|kechik|kech qol|ofisda|ishda"
_ABOUT = re.compile(rf"\bkim(?:lar)?\b[^.?!\n]{{0,40}}\b(?:{_CAME})|\bkel(?:di|gan|madi|magan)mi\b|\bkech qol"
                    r"|\b(?:ofis|ish)ga\s+(?:kel|yetib)")
_OTHER_ARRIVALS = re.compile(r"mijoz|klient|buyurtma|uchrashuv|\blid|toʻlov|\bpul|javob|xabar|fayl")

_FOR_OWNER = (
    "(Davomat savoliga shu roʻyxatdan javob ber. «Kelmagan» — hali belgi qoʻymagan degani, ofisda boʻlishi ham "
    "mumkin. Baza ulangan: keyin tekshirib yozaman deb vaʼda berma.)"
)
_FOR_MEMBER = (
    "(Bu faqat soʻragan odamning oʻz belgisi. Boshqalarning davomatini aytma: toʻliq roʻyxatni rahbar soʻraydi.)"
)
_NOT_LINKED = "Soʻragan odam davomat roʻyxatida yoʻq. Ulanish: botga shaxsiy chatda /ulanish Ism Familiya."
_UNREADABLE = "[DAVOMAT]\n(Davomat bazasini hozir oʻqib boʻlmadi — kim kelganini tasdiqlay olmaysan.)"


def about(text: str) -> bool:
    """Xodimlarning ishga kelgani haqidagi gapmi (mijoz, lid yoki toʻlov kelishi emas)."""
    clean = plain(text)
    if "davomat" in clean:
        return True
    return _ABOUT.search(clean) is not None and _OTHER_ARRIVALS.search(clean) is None


async def block(question: str, asker_id: int, *, db: Any = None, now: Optional[datetime] = None) -> str:
    """Prompt uchun ``[DAVOMAT]`` bloki; savol davomat haqida boʻlmasa boʻsh matn."""
    if not about(question):
        return ""
    from src.services.core.jamoa_ritm.facts import _data
    from src.time_utils import get_local_now

    now = now or get_local_now()
    owner = bot_flow._is_owner(asker_id)
    try:
        if db is None:
            from src.database_pool import db_pool as db
        lines = await bot_flow.today_lines(db, now.date(), public=True, only=None if owner else asker_id)
    except Exception:
        logger.error("[ATT-GROUP] davomat oʻqilmadi", exc_info=True)
        return _UNREADABLE
    if not lines:
        lines = ["Hali hech kim ulanmagan." if owner else _NOT_LINKED]
    head = f"[DAVOMAT — manba: Oisha davomat bazasi, {now:%Y-%m-%d}, soat {now:%H:%M} holati]"
    return "\n".join([head, *(f"- {_data(line, 120)}" for line in lines), _FOR_OWNER if owner else _FOR_MEMBER])
