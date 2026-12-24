"""Sotuv guruhida hashtagsiz nom tekshiruvi soʻrovini koʻrsa, Oisha toʻgʻri shaklni eslatadi."""
from __future__ import annotations

import logging
from functools import partial
from typing import Any

from src.context import app_ctx
from src.handlers.sales_payment_congrats import _send_as_oisha, topic_id
from src.services.core.name_checks.coach import maybe_remind
from src.time_utils import get_local_now

logger = logging.getLogger("TekshiruvCoachHandler")


async def tekshiruv_coach_handler(event: Any) -> None:
    if getattr(event, "out", False):
        return
    try:
        sender = await event.get_sender()
        if getattr(sender, "bot", False):
            return
        db = app_ctx.msg_controller.db if app_ctx.msg_controller else None
        send = partial(_send_as_oisha, thread_id=topic_id(event.message))
        await maybe_remind(event, db=db, send=send, now=get_local_now())
    except Exception:
        logger.warning("[TEKSHIRUV_COACH] handler failed", exc_info=True)
