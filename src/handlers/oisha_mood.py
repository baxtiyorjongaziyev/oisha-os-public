"""``/kayfiyat`` yoki «Oisha, kayfiyating qanday?» — javob: hozirgi holat GIFʼi va bir qator matn.

Har kimga ishlaydi: shaxsiy chatda ham, bot bor guruhda ham. Guruhda ism, buyruq yoki
Oishaning xabariga javob shart. Jamoadan tashqari odamga ichki xato va kutish aytilmaydi.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.services.core.oisha_mood import (
    MoodDeliveryUnknown, MoodStore, allowed_chats, current_mood, names_oisha, send_with_mood, wants_mood,
)

logger = logging.getLogger(__name__)


def _replies_to_oisha(message: Any) -> bool:
    author = getattr(getattr(message, "reply_to_message", None), "from_user", None)
    return str(getattr(author, "username", "") or "").lower() == "jonairobot"


async def is_mood_question(message: Any) -> bool:
    text = getattr(message, "text", None)
    user = getattr(message, "from_user", None)
    if not wants_mood(text) or user is None or getattr(user, "is_bot", False):
        return False
    return message.chat.type == "private" or names_oisha(text) or _replies_to_oisha(message)


async def _is_internal(chat_id: Any) -> bool:
    try:
        return int(chat_id) in await asyncio.to_thread(allowed_chats)
    except Exception:
        logger.warning("[MOOD] Chat roʻyxati oʻqilmadi, begona deb olindi.", exc_info=True)
        return False


async def answer_mood(message: Any) -> None:
    from src.time_utils import get_local_now

    store = MoodStore()
    public = not await _is_internal(message.chat.id)
    mood, text = await asyncio.to_thread(current_mood, store, get_local_now(), public=public)
    private = message.chat.type == "private"
    try:
        sent = await send_with_mood(
            mood, message.chat.id, text, event=False, asked=True, store=store,
            reply_to=None if private else message.message_id,
            thread_id=message.message_thread_id if getattr(message, "is_topic_message", False) else None,
        )
    except MoodDeliveryUnknown:
        logger.warning("[MOOD] Javob yetgani nomaʼlum, takrorlanmaydi.")
        return
    if not sent:
        await message.answer(text)


def register_oisha_mood_handlers(dispatcher: Any) -> None:
    dispatcher.message.register(answer_mood, is_mood_question)
