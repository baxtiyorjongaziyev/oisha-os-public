"""AI Chat Manager: jim qolgan dialoglardan zayavka ajratish (5 daqiqada bir)."""

from __future__ import annotations

import asyncio
import logging

from src.context import app_ctx

logger = logging.getLogger("ChatManagerScheduler")

_INTERVAL_SECONDS = 300


async def chat_manager_extract_loop() -> None:
    await asyncio.sleep(30)
    from src.services.core.chat_manager import extractor, responder, phone_watch
    from src.services.utils.free_ai_router import get_free_ai_router

    router = get_free_ai_router()
    while True:
        amocrm = getattr(getattr(app_ctx.msg_controller, "crm", None), "amocrm", None)
        try:
            created = await extractor.run_cycle(router, amocrm)
            if created:
                logger.info("[CHAT-MANAGER] %s ta yangi zayavka", created)
        except Exception:  # noqa: BLE001 - loop must survive one bad cycle
            logger.exception("[CHAT-MANAGER] extraction cycle failed")
        try:
            drafts = await responder.run_followups(router)
            if drafts:
                logger.info("[CHAT-MANAGER] %s ta eslatma qoralamasi", drafts)
        except Exception:  # noqa: BLE001
            logger.exception("[CHAT-MANAGER] follow-up cycle failed")
        try:
            await phone_watch.run()
        except Exception as exc:  # noqa: BLE001
            logger.warning(type(exc).__name__)
        await asyncio.sleep(_INTERVAL_SECONDS)


async def direct_intake_loop() -> None:
    """Scan independently of AI responses and Telegram history reads."""
    from src.services.core.instagram import direct_intake

    await asyncio.sleep(30)
    while True:
        try:
            await direct_intake.run()
        except Exception as exc:
            logger.warning("Instagram Direct scan deferred: %s", type(exc).__name__)
        await asyncio.sleep(60)
