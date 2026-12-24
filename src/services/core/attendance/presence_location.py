"""Suhbat ichida jonli lokatsiya soʻrash (owner, 2026-12-24).

"Keldingiz" belgisini faqat lokatsiya qoʻyadi (``auto_presence``). Ofisdagi xodimdan u darhol
soʻraladi. Yoʻldagi xodim yoqib qoʻysa, ofis hududiga kirganda belgi oʻzi qoʻyiladi.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Optional

from src.services.core.attendance import presence_chat as pc, presence_words as words, repo

logger = logging.getLogger(__name__)

_STEPS = "📎 → Lokatsiya → «Jonli lokatsiyani ulashish»"
_BUTTON = "Yoki pastdagi «📍 Keldim» tugmasini bosing."
IF_IN_OFFICE = "Ofisda boʻlsangiz, "
IF_ARRIVED = "Yetib kelgan boʻlsangiz, "
ON_THE_WAY = (
    f"Yoʻlda jonli lokatsiyangizni yoqib qoʻying: {_STEPS} → «1 soat». "
    "Ofisga kirganingizda «keldingiz» deb oʻzim belgilab qoʻyaman."
)
PRIVACY = "Joylashuvingizni saqlamayman, faqat ofisga kelganingizni belgilayman."


def at_office(lead: str = "") -> str:
    ask = f"{lead}jonli lokatsiyangizni yuboring, «keldingiz» deb belgilab qoʻyaman."
    return f"{ask[0].upper()}{ask[1:]}\n{_STEPS} → «15 daqiqa».\n{_BUTTON}"


async def checked_in(db, telegram_id: int, day: str) -> bool:
    emp = await repo.employee_by_telegram(db, str(telegram_id))
    return emp is not None and await repo.confirmed_exists(db, int(emp["id"]), day, "check_in")


async def needed(db, telegram_id: int, day: str, status: str, before: Optional[str]) -> Optional[str]:
    """Shu javobdan keyin lokatsiya soʻraladigan holat (office, on_way) yoki None. Yoʻlda bir marta soʻraladi."""
    if status not in (pc.OFFICE, pc.ON_WAY) or (status == pc.ON_WAY and before == pc.ON_WAY):
        return None
    return None if await checked_in(db, telegram_id, day) else status


def asks_help(row, text: str) -> bool:
    """Lokatsiya soʻralgan xodim shu haqida yozdi: "qanday yuboraman?", "lokatsiya nimaga kerak?"."""
    return (row is not None and row["status"] in (pc.OFFICE, pc.ON_WAY) and words.about_location(text)
            and words.by_rules(text) in (None, row["status"]))


async def help_reply(name: str, text: str, generate: pc.Generate) -> str:
    """Xodimning gapiga mos bitta gap. Qadamlar tayyor matndan qoʻshiladi: AI ularni toʻqimaydi."""
    prompt = (
        f"Sen {name}dan ofisga kelganini belgilash uchun jonli lokatsiya soʻragansan. "
        f"U yozdi: {json.dumps(text[:500], ensure_ascii=False)}\n"
        f"Gapiga mos bitta qisqa, iliq gap yoz. Bilganing shu: {PRIVACY} Yuborish qadamlarini yozma, "
        "ular sening gapingdan keyin turadi. Savol berma, majburlama. Faqat gapni yoz."
    )
    try:
        reply = pc._clean(await generate(pc._STYLE, prompt))
    except Exception as exc:  # noqa: BLE001 - AI ishlamasa tayyor gap ketadi
        logger.warning("[PRESENCE] lokatsiya yordami AI bilan tuzilmadi: %s", type(exc).__name__)
        reply = ""
    return reply if reply and "?" not in reply else PRIVACY


async def shared(db, telegram_id: int, now: datetime, *, on_way: bool) -> None:
    """Savolga soʻz oʻrniga lokatsiya yubordi, lekin hali ofisda emas: bu ham javob."""
    from src.services.core.attendance import presence_talk

    day = now.date().isoformat()
    row = await pc.get(db, day, telegram_id)
    if row is None or row["status"] not in (pc.ASKED, pc.UNCLEAR, pc.NO_REPLY):
        return
    await pc._set(db, day, telegram_id, status=pc.ON_WAY if on_way else pc.UNCLEAR)
    await presence_talk._save(db, day, telegram_id, said_at=int(now.timestamp()))
