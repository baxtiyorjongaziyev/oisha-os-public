"""«Kayfiyating qanday?» savoliga Oishaning hozirgi haqiqiy holati."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from src.services.core.oisha_mood.store import (
    BUSY, CALM, GLAD, PUBLIC_MOODS, SAD, SLEEP, WAITING, MoodStore,
)

EVENT_WINDOW_SECONDS = 3 * 3600
WORK_HOURS = range(9, 19)

# "Aisha" ataylab yoʻq: jamoada shu ismli odam bor.
_NAME = r"(?:@jonairobot|o[iy]i?sha(?:xon|jon)?|о[ий]и?ша(?:хон|жон)?)"
_LATIN = (
    r"(?:(?:bugun|hozir)\s+)?(?:kayfiyat(?:ing|ingiz|laring|laringiz)?(?:\s+(?:qalay|qanday|qanaqa|yaxshimi))?"
    r"|holat(?:ing|ingiz)\s+(?:qalay|qanday|qanaqa))"
)
_CYRILLIC = (
    r"(?:(?:бугун|ҳозир|хозир)\s+)?(?:кайфият(?:инг|ингиз)?(?:\s+(?:[қк]алай|[қк]андай|[қк]ана[қк]а|яхшими))?"
    r"|[ҳх]олат(?:инг|ингиз)\s+(?:[қк]алай|[қк]андай|[қк]ана[қк]а)|как(?:ое)?\s+(?:у\s+тебя\s+)?настроение)"
)
_ASK_RE = re.compile(
    rf"^\W*(?:/kayfiyat(?:@jonairobot)?|(?:{_NAME}\W+)*(?:{_LATIN}|{_CYRILLIC})(?:\W+{_NAME})?)\W*$",
    re.IGNORECASE,
)
_CALLED_RE = re.compile(rf"^\W*/kayfiyat|(?<!\w){_NAME}(?!\w)", re.IGNORECASE)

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
# Mijoz va begonalar uchun: ichki xato, kutish va ish tafsiloti aytilmaydi.
_PUBLIC_TEXT = {
    GLAD: "Xursandman! Bugun ishlarim yurishyapti.",
    BUSY: "Ishdaman, kayfiyatim joyida.",
    SLEEP: "Tun, dam olyapman.",
    CALM: "Kayfiyatim yaxshi.",
}


def wants_mood(text: Optional[str]) -> bool:
    """Butun xabar Oishaning kayfiyati haqidagi savol boʻlsa True."""
    return bool(_ASK_RE.match((text or "").strip()))


def names_oisha(text: Optional[str]) -> bool:
    """Savolda Oishaning ismi, @jonairobot yoki buyruq bor (guruh va egasining shaxsiy chati uchun shart)."""
    return bool(_CALLED_RE.search(text or ""))


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "hozirgina"
    return f"{minutes} daqiqa oldin" if minutes < 60 else f"{minutes // 60} soat oldin"


def current_mood(store: MoodStore, now: datetime, *, public: bool = False) -> tuple[str, str]:
    """Oxirgi 3 soatdagi hodisa, boʻlmasa kun vaqti: (holat, matn). ``public`` — jamoadan tashqari odamga."""
    from src.time_utils import is_quiet_hours

    event = store.last_event(EVENT_WINDOW_SECONDS)
    if event and event[0] in _EVENT_TEXT and (not public or event[0] in PUBLIC_MOODS):
        if public:
            return event[0], _PUBLIC_TEXT[event[0]]
        return event[0], _EVENT_TEXT[event[0]].format(ago=_ago(event[1]))
    mood = SLEEP if is_quiet_hours(now) else BUSY if now.hour in WORK_HOURS else CALM
    return mood, (_PUBLIC_TEXT if public else _TIME_TEXT)[mood]
