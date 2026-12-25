"""``/kayfiyat`` yoki «Oisha, kayfiyating qanday?» — javob: hozirgi holat GIFʼi va bir qator matn.

Faqat egasi va jamoa: shaxsiy chat yoki ichki guruh. Guruhda ism yoki buyruq shart.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from src.services.core.oisha_mood import MoodStore, allowed_chats, current_mood, send_with_mood, wants_mood

logger = logging.getLogger(__name__)

_CALLED_RE = re.compile(r"^\W*(?:/kayfiyat|oisha)", re.IGNORECASE)


async def is_mood_question(message: Any) -> bool:
    text = getattr(message, "text", None)
    user = getattr(message, "from_user", None)
    if not wants_mood(text) or user is None or getattr(user, "is_bot", False):
        return False
    if message.chat.type != "private" and not _CALLED_RE.match(text):
        return False
    try:
        return int(message.chat.id) in await asyncio.to_thread(allowed_chats)
    except Exception:
        logger.warning("[MOOD] Chat roʻyxati oʻqilmadi.", exc_info=True)
        return False


async def answer_mood(message: Any) -> None:
    from src.time_utils import get_local_now

    store = MoodStore()
    mood, text = await asyncio.to_thread(current_mood, store, get_local_now())
    private = message.chat.type == "private"
    sent = await send_with_mood(
        mood, message.chat.id, text, event=False, asked=True, store=store,
        reply_to=None if private else message.message_id,
        thread_id=message.message_thread_id if getattr(message, "is_topic_message", False) else None,
    )
    if not sent:
        await message.answer(text)


def register_oisha_mood_handlers(dispatcher: Any) -> None:
    dispatcher.message.register(answer_mood, is_mood_question)
