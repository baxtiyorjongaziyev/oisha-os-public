"""Xodim "menga X deb murojaat qil" desa, Oisha buni eslab qoladi.

Egasi (2026-12-16): "kimdir manga bunday ism bilan murojaat qil desa xotirasiga yozib
qoʻysin va shunday gaplashsin". Faqat jamoa roʻyxatidagi xodimlar uchun ishlaydi:
botga shaxsiy chatda yozilsa yoki guruhda botga javob/«Oisha» deb murojaat qilinsa.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any, Optional

from src.services.core.crm.staff_tg_names import parse_call_me, record_preferred

logger = logging.getLogger("AddressHandler")

CALL_ME_RE = (
    r"(?i)((menga|meni|manga|mani)\s+.{2,40}?\s+deb\s+(murojaat|chaqir|ata|yoz|gapir|ayt)"
    r"|(называй|зови)\s+меня\s|обращайся\s+ко\s+мне|\bcall\s+me\s)"
)
_OISHA_RE = re.compile(r"(?i)\boisha\b|@\w*bot\b")


def _addressed_to_bot(message: Any) -> bool:
    chat_type = getattr(getattr(message, "chat", None), "type", "")
    if chat_type == "private":
        return True
    reply = getattr(message, "reply_to_message", None)
    reply_from = getattr(reply, "from_user", None)
    if reply_from is not None and getattr(reply_from, "is_bot", False):
        return True
    return bool(_OISHA_RE.search(getattr(message, "text", "") or ""))


def _staff_member(user_id: Optional[int]) -> Any:
    if not user_id:
        return None
    from src.services.core.crm.team_roster import find_staff

    return find_staff(int(user_id))


def wants_call_me(message: Any) -> bool:
    """Filtr: botga yozilgan, xodimdan kelgan va ichida yangi ism bor xabar."""
    if not _addressed_to_bot(message):
        return False
    if not parse_call_me(getattr(message, "text", "") or ""):
        return False
    return _staff_member(getattr(getattr(message, "from_user", None), "id", None)) is not None


async def handle_call_me(message: Any, *, db_path: Optional[str] = None) -> bool:
    """Ismni saqlab, tasdiq yuboradi. Xodim yoki ism boʻlmasa False."""
    if not wants_call_me(message):
        return False
    text = getattr(message, "text", "") or ""
    name = parse_call_me(text)
    user_id = getattr(getattr(message, "from_user", None), "id", None)
    member = _staff_member(user_id)
    if db_path is None:
        from src.services.core.crm.team_roster import DEFAULT_DB_PATH

        db_path = DEFAULT_DB_PATH
    if not record_preferred(user_id, name, db_path, said_text=text):
        await message.answer("Ismni saqlay olmadim, birozdan keyin yana yozib koʻring.")
        return True
    logger.info("[ADDRESS] %s endi '%s' deb ataladi", member.slug, name)
    await message.answer(f"Xoʻp, endi sizga «{html.escape(name)}» deb murojaat qilaman.")
    return True


def register_address_handlers(dp: Any) -> None:
    from aiogram import F

    async def _filter(message: Any) -> bool:
        try:
            return wants_call_me(message)
        except Exception:
            logger.debug("[ADDRESS] filtr xatosi", exc_info=True)
            return False

    @dp.message(F.text.regexp(CALL_ME_RE), _filter)
    async def _call_me(message: Any) -> None:
        await handle_call_me(message)
