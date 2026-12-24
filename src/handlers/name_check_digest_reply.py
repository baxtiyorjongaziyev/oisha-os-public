"""Kappanboy ertalabki nom tekshiruvlari roʻyxatiga raqam yozib reply qiladi -> belgilanadi.

Faqat Oisha yuborgan va saqlangan roʻyxat xabariga qilingan reply qabul qilinadi.
Belgilangan nom keyingi kunlardagi roʻyxatda chiqmaydi.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from src.handlers.missing_phone_reply import _is_authorized_staff, _msg_text
from src.services.core.name_checks import digest as nd

logger = logging.getLogger("OishaNameCheckReply")


def _reply_ref(message: Any) -> Optional[tuple]:
    reply = getattr(message, "reply_to_message", None)
    chat = getattr(message, "chat", None)
    if reply is None or chat is None:
        return None
    return int(getattr(chat, "id", 0) or 0), int(getattr(reply, "message_id", 0) or 0)


async def handle_name_check_reply(message: Any, *, db: Any, is_admin: Callable[[int], bool]) -> str:
    """Natija kodi testlar uchun qaytariladi."""
    ref = _reply_ref(message)
    if not ref:
        return "ignored"
    state = await nd.load_message(db, *ref)
    if not state:
        return "ignored"
    user = getattr(message, "from_user", None)
    if not _is_authorized_staff(user, is_admin):
        return "not_staff"
    keys = list(state["keys"])
    numbers = nd.parse_done_numbers(_msg_text(message), len(keys))
    if not numbers:
        await message.reply("Raqamini yozing, masalan: 1, 3. Shunda oʻsha nomlarni belgilayman.", parse_mode=None)
        return "no_numbers"
    from src.time_utils import get_local_now

    actor = getattr(user, "first_name", None) or getattr(user, "username", None) or "Xodim"
    await nd.mark_done(db, [keys[n - 1] for n in numbers], actor, get_local_now())
    listed = ", ".join(str(n) for n in numbers)
    await message.reply(f"Belgilandi: {listed}. Ertangi roʻyxatda chiqmaydi.", parse_mode=None)
    logger.info("[NAME_CHECK_REPLY] %s marked %s", actor, listed)
    return "marked"


def register_name_check_reply_handlers(dispatcher: Any, *, is_admin: Callable[[int], bool], db: Any) -> None:
    msg_router = getattr(dispatcher, "message", None)
    if msg_router is None:
        return

    async def _matches(message: Any) -> bool:
        try:
            ref = _reply_ref(message)
            return bool(ref and _msg_text(message) and await nd.load_message(db, *ref))
        except Exception:
            logger.debug("[NAME_CHECK_REPLY] filter skipped", exc_info=True)
            return False

    async def _handle(message: Any) -> None:
        try:
            await handle_name_check_reply(message, db=db, is_admin=is_admin)
        except Exception:
            logger.error("[NAME_CHECK_REPLY] Javobni qayta ishlashda xato.", exc_info=True)

    msg_router.register(_handle, _matches)
    logger.info("[NAME_CHECK_REPLY] Nom tekshiruvi roʻyxati javobi handleri faol.")
