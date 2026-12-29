"""Accept Academy commands only in a staff member's own Telegram DM."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any

from src.services.core.academy_exam import practice

logger = logging.getLogger(__name__)


def _matches(message: Any) -> bool:
    user = getattr(message, "from_user", None)
    chat = getattr(message, "chat", None)
    text = (getattr(message, "text", None) or "").strip()
    return bool(
        user and not user.is_bot and chat and chat.type == "private"
        and chat.id == user.id and not getattr(message, "business_connection_id", None)
        and not getattr(message, "forward_origin", None)
        and text and text.split(maxsplit=1)[0].lower() in {"/academy", "/imtihon", "/javob"}
    )


async def _handle(message: Any) -> None:
    try:
        answer = await asyncio.to_thread(
            practice, message.from_user.id, message.message_id, message.text.strip().lower()
        )
    except (sqlite3.Error, RuntimeError, ImportError, OSError, ValueError) as exc:
        logger.error("Academy practice unavailable (%s)", type(exc).__name__)
        return
    if answer:
        await message.answer(answer, parse_mode=None)


def register_academy_exam_handlers(dispatcher: Any) -> None:
    dispatcher.message.register(_handle, _matches)
