"""Rahbarning bayram kunlari haqidagi javobi (@jonairobot bilan shaxsiy chat). Boshqa gaplari keyingi handlerlarga oʻtadi."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.services.core.attendance import holiday_talk, presence_chat
from src.time_utils import get_local_now

logger = logging.getLogger(__name__)
_NOT_HEARD = "Ovozingizni eshita olmadim, shuni yozib yuborsangiz."
_one_at_a_time = asyncio.Lock()


def _from_owner(message: Any) -> bool:
    """Rahbar oʻzi yozgan (forward emas, buyruq emas) shaxsiy xabar."""
    from src.settings import settings

    user, owner = getattr(message, "from_user", None), int(getattr(settings, "OWNER_ID", 0) or 0)
    return (presence_chat.enabled() and bool(owner) and user is not None and int(user.id) == owner
            and getattr(message.chat, "type", "") == "private" and not getattr(message, "forward_origin", None)
            and not (getattr(message, "text", None) or "").startswith("/"))


async def tell_askers(bot: Any, answer: holiday_talk.Answer) -> None:
    """Kunni soʻragan xodimlarga javobni aytadi. Bittasiga yetmasa, qolganlariga baribir boradi."""
    for telegram_id, text in answer.tell:
        try:
            await bot.send_message(telegram_id, text, parse_mode=None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[HOLIDAY] xodimga xabar yetmadi: %s", type(exc).__name__)


async def handle_owner(message: Any, db: Any) -> bool:
    """False: gap bayram haqida emas."""
    from src.handlers.presence_chat_reply import _SPEECH, _real_reply, _see_and_hear
    from src.services.core.telegram.telegram_ai_features import get_owner_topic_id

    reply = _real_reply(message)
    reply_to = None if reply is None else int(reply.message_id)
    here = getattr(message, "message_thread_id", None) == get_owner_topic_id("hr")
    async with _one_at_a_time:
        try:
            text = getattr(message, "text", None) or ""
            if (not text and any(getattr(message, kind, None) for kind in _SPEECH)
                    and await holiday_talk.expects_voice(db, get_local_now(), reply_to, here)):
                text = await _see_and_hear(message)
                if not text:
                    await message.answer(_NOT_HEARD, parse_mode=None)
                    return True
            answer = await holiday_talk.hear(db, text, get_local_now(), reply_to=reply_to, here=here) if text else None
        except Exception:
            logger.error("[HOLIDAY] Rahbarning javobi tushunilmadi.", exc_info=True)
            return False
        if answer is None:
            return False
        try:
            sent = await message.answer(answer.reply, parse_mode=None)
            if answer.talk is not None:
                await holiday_talk.sent(db, answer.talk, int(sent.message_id))
        except Exception:
            logger.error("[HOLIDAY] Rahbarga javob yuborilmadi.", exc_info=True)
    await tell_askers(message.bot, answer)
    return True


def register_holiday_handlers(dispatcher: Any, db: Any) -> None:
    async def _handler(message: Any) -> None:
        from aiogram.dispatcher.event.bases import SkipHandler

        if not await handle_owner(message, db):
            raise SkipHandler

    dispatcher.message.register(_handler, _from_owner)
