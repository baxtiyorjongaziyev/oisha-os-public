"""
Daily trigger for the repetition advisor (systematizer/repetition_advisor.py).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from src.context import app_ctx
from src.schedulers.main_loop.helpers import _is_due

logger = logging.getLogger("OishaScheduler")


async def run_repetition_job(now: datetime, task: Any) -> None:
    """Once a day at 10:30 start the scan in the background (it reads many dialogs)."""
    if not _is_due(now, 10, 30) or getattr(task, "_repetition_day", None) == now.date():
        return
    running = getattr(task, "_repetition_task", None)
    if running is not None and not running.done():
        return
    # Clients live on app_ctx (telegram_session bootstrap), not on src.main globals.
    client = getattr(app_ctx, "client", None)
    bot = getattr(app_ctx, "bot_runtime", None) or getattr(app_ctx, "bot_client", None)
    if not (client and bot):
        # Not marked: the next tick inside the 10:30 window tries again.
        logger.warning("[SCHEDULE][REPETITION_ADVISOR] userbot or bot runtime not ready; will retry")
        return
    task._repetition_day = now.date()
    from src.services.core.systematizer.repetition_advisor import run_repetition_advisor

    async def _run() -> None:
        try:
            await run_repetition_advisor(client, bot, now=now)
        except Exception as exc:
            logger.error("[SCHEDULE][REPETITION_ADVISOR] %s", exc)

    task._repetition_task = asyncio.create_task(_run(), name="repetition_advisor")
