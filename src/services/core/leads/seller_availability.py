"""Yangi lid berishdan oldin: sotuvchi hozir lid ola oladimi.

Owner qoidalari (2026-12-16, 2026-12-21):
- Omeganzerin: chorshanba kuni va juma 11:00–14:00 da yangi lid olmaydi. Yakshanba oladi.
- Tetamura: dars vaqtida, darsdan 1 soat oldin va 1 soat keyin avval "Oʻqishdamisiz?" deb
  soʻraladi. Kanikul yoki imtihon jadvalni oʻzgartirishi mumkin, shuning uchun jadvalning oʻzi
  lidni rad etmaydi va ofisda ekanini ham isbotlamaydi: lid davomat tasdiqlasa beriladi.
"""
from __future__ import annotations

import html
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from src.private_identity import real_text
from src.services.core.staff_schedule import SCHEDULES, has_schedule

# slug -> (ISO hafta kuni, boshlanish soati, tugash soati)
NO_LEAD: Dict[str, Tuple[Tuple[int, int, int], ...]] = {real_text("omeganzerin"): ((3, 0, 24), (5, 11, 14))}
CLASS_MARGIN = timedelta(hours=1)
CONFIRM_SEC = 5 * 60

BLOCKED = "Hozir sizga yangi lid berilmaydi (dam olish yoki band vaqtingiz)."
NOT_IN_OFFICE = (
    "Davomatda ishxonada emassiz, lid berilmadi. Ishda boʻlsangiz, botda /keldim belgisini qoʻyib, qayta bosing."
)
ASK_CLASS = "Oʻqishdamisiz? Oʻqishda boʻlsangiz, lidni olmang. Ishda boʻlsangiz, tugmani yana bir marta bosing."

# (telegram_id, lid) -> savol berilgan vaqt. Bot qayta ishga tushsa, savol yana bir marta beriladi.
_asked: Dict[Tuple[int, int], float] = {}


def is_blocked(slug: str, now: datetime) -> bool:
    return any(
        now.isoweekday() == day and start <= now.hour < end for day, start, end in NO_LEAD.get(slug, ())
    )


def near_class(slug: str, now: datetime) -> bool:
    """Dars vaqti, undan 1 soat oldin yoki 1 soat keyin."""
    for kind, start, end in SCHEDULES.get(slug, {}).get(now.weekday(), []):
        if kind != "class":
            continue
        begin, finish = (
            now.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0) for t in (start, end)
        )
        if begin - CLASS_MARGIN <= now < finish + CLASS_MARGIN:
            return True
    return False


def _confirmed(uid: int, lid: int) -> bool:
    """Birinchi bosish savol beradi, CONFIRM_SEC ichidagi ikkinchisi "ishdaman" degani."""
    now = time.monotonic()
    for key in [k for k, asked in _asked.items() if now - asked > CONFIRM_SEC]:
        del _asked[key]
    if _asked.pop((uid, lid), None) is not None:
        return True
    _asked[(uid, lid)] = now
    return False


async def refusal(pool: Any, slug: str, uid: int, lid: int, now: datetime) -> Optional[str]:
    """Lid berilmasa, sotuvchiga koʻrsatiladigan matn; berilsa None."""
    if is_blocked(slug, now):
        return BLOCKED
    if not has_schedule(slug):
        return None
    from src.services.core.leads.ready_leads import in_office

    if not await in_office(pool, uid):
        return NOT_IN_OFFICE
    if near_class(slug, now) and not _confirmed(uid, lid):
        return ASK_CLASS
    return None


def mentions(now: datetime) -> str:
    """Hozir lid berish mumkin boʻlgan sotuvchilar, @username bilan (Telegram ularga xabar beradi)."""
    from src.services.call_analytics.seller_ownership import SELLER_ENUMS
    from src.services.core.crm.team_roster import get_active_staff

    return " ".join(
        f"@{html.escape(m.tg_username.lstrip('@'))}" if m.tg_username else m.tg_html_mention()
        for m in get_active_staff(roles=("seller",))
        if m.slug in SELLER_ENUMS and not is_blocked(m.slug, now)
    )
