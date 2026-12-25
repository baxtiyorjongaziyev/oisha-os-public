"""Jamoa guruhida aʼzoning muddat soʻroviga javobini ushlaydi.

Faqat (a) Oisha xabariga reply boʻlsa yoki (b) qisqa xabar (``MAX_SHORT`` belgigacha,
masalan "ha", "dushanba") boʻlsa koʻriladi. Ochiq kelishuv boʻlmasa yoki javob
tushunarsiz boʻlsa — xabar odatdagidek boshqa handlerlarga oʻtadi.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

MAX_SHORT = 40


async def try_handle_reply(message: Any, negotiator: Any, group_id: Optional[int]) -> bool:
    """True — javob kelishuv sifatida qayta ishlandi (boshqa handlerlarga berilmasin)."""
    try:
        chat = getattr(message, "chat", None)
        user = getattr(message, "from_user", None)
        if chat is None or user is None or getattr(user, "is_bot", False):
            return False
        if group_id is None or getattr(chat, "id", None) != group_id:
            return False
        text = (getattr(message, "text", None) or "").strip()
        if not text or text.startswith("/"):
            return False
        reply = getattr(message, "reply_to_message", None)
        reply_user = getattr(reply, "from_user", None) if reply is not None else None
        bot = getattr(message, "bot", None)
        own_id = getattr(bot, "id", None)
        # Faqat Oishaning oʻz xabariga reply hisoblanadi (boshqa botlarga emas)
        to_bot = bool(reply_user is not None and own_id is not None and getattr(reply_user, "id", None) == own_id)
        from src.services.core.team_negotiation.autonomous import enabled
        if enabled():
            # Eslatma GIF bilan ketgan boʻlsa matn caption ichida turadi.
            parts = (getattr(reply, "text", None) or getattr(reply, "caption", None) or "").split()
            if not to_bot or not parts:
                return False
            return await negotiator.handle_reply(int(user.id), text, reference=parts[0]) is not None
        if not to_bot and len(text) > MAX_SHORT:
            return False
        return await negotiator.handle_reply(int(user.id), text) is not None
    except Exception:
        logger.error("[NEGOTIATION] Javobni qayta ishlashda xato.", exc_info=True)
        return False
