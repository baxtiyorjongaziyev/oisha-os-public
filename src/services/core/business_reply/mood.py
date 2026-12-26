"""Mijoz egasining shaxsiy chatida «Oisha, kayfiyating qanday?» desa: holat GIFʼi bilan javob.

Ism shart: ismsiz «kayfiyating qanday?» egasining oʻziga berilgan savol. Javob tayyor bir qator,
model yozmaydi, shuning uchun qoralama rejimida ham tasdiqsiz ketadi (egasi, 2026-12-25:
"mijozlarga ham joʻnataversin"). /pause_auto va shaxsiy papka bu yerda ham toʻxtatadi.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)

SELF_INTRO = "Bu Oisha, sunʼiy yordamchi. "  # xabar egasining nomidan koʻrinadi


async def answer(message: Dict[str, Any], connection: Dict[str, Any]) -> bool:
    """True — javob ketdi (yoki yetgani nomaʼlum). False — xabar odatdagi yoʻldan boradi."""
    from src.services.core import oisha_mood as om
    from src.services.core.business_reply import handler
    from src.time_utils import get_local_now

    text = str(message.get("text") or "")
    chat_id = handler._int((message.get("chat") or {}).get("id"))
    if not (chat_id and om.wants_mood(text) and om.names_oisha(text) and handler._can_reply(connection)):
        return False
    try:
        if await handler._kill_switch_pulled() or await handler._personal_contact_reason(chat_id):
            return False
        store = om.MoodStore()
        mood, reply = await asyncio.to_thread(om.current_mood, store, get_local_now(), public=True)
        return await om.send_with_mood(
            mood, chat_id, SELF_INTRO + reply, event=False, asked=True, store=store,
            business_connection_id=str(message.get("business_connection_id") or ""),
        )
    except om.MoodDeliveryUnknown:
        logger.warning("[BIZ] holat javobi yetgani nomaʼlum, takrorlanmaydi")
        return True
    except Exception:
        logger.exception("[BIZ] holat javobi yuborilmadi")
        return False
