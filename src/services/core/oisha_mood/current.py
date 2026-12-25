"""«Kayfiyating qanday?» savoliga Oishaning hozirgi haqiqiy holati."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from src.services.core.oisha_mood.store import (
    BUSY, CALM, GLAD, SAD, SLEEP, WAITING, MoodStore,
)

EVENT_WINDOW_SECONDS = 3 * 3600
WORK_HOURS = range(9, 19)

_ASK_RE = re.compile(
    r"^\W*(?:/kayfiyat(?:@\w+)?|(?:oisha(?:xon)?\W+)?"
    r"(?:(?:bugun|hozir)\s+)?(?:kayfiyat(?:ing|ingiz|laring|laringiz)?(?:\s+(?:qalay|qanday|qanaqa|yaxshimi))?"
    r"|holat(?:ing|ingiz)\s+(?:qalay|qanday|qanaqa)))\W*$",
    re.IGNORECASE,
)

_EVENT_TEXT = {
    GLAD: "Xursandman! Yaqinda bitta ish yakunlandi ({ago}).",
    SAD: "Biroz xafaman. Bitta ishim xato bilan toʻxtadi ({ago}).",
    WAITING: "Zerikyapman. Yuborgan savolimga javob kutyapman ({ago} eslatdim).",
}
_TIME_TEXT = {
    SLEEP: "Tun, dam olyapman. Yozsangiz, uygʻonaman.",
    BUSY: "Ishdaman. Oxirgi 3 soatda xato chiqmadi.",
    CALM: "Kayfiyatim yaxshi. Oxirgi 3 soatda xato chiqmadi.",
}


def wants_mood(text: Optional[str]) -> bool:
    """Butun xabar Oishaning kayfiyati haqidagi savol boʻlsa True."""
    return bool(_ASK_RE.match((text or "").strip()))


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "hozirgina"
    return f"{minutes} daqiqa oldin" if minutes < 60 else f"{minutes // 60} soat oldin"


def current_mood(store: MoodStore, now: datetime) -> tuple[str, str]:
    """Oxirgi 3 soatdagi hodisa, boʻlmasa kun vaqti: (holat, matn)."""
    from src.time_utils import is_quiet_hours

    event = store.last_event(EVENT_WINDOW_SECONDS)
    if event and event[0] in _EVENT_TEXT:
        return event[0], _EVENT_TEXT[event[0]].format(ago=_ago(event[1]))
    mood = SLEEP if is_quiet_hours(now) else BUSY if now.hour in WORK_HOURS else CALM
    return mood, _TIME_TEXT[mood]
