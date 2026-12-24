"""Avtomatik upsell: har 10 daqiqada «Sotuv boʻldi» lidlarini tekshiradi.

Qoidalar `src/services/core/leads/upsell.py` da. Oʻchirish: UPSELL_ENABLED=0.
"""
from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger("UpsellScheduler")

_INTERVAL_SECONDS = 600


async def upsell_loop() -> None:
    from src.database_pool import db_pool
    from src.schedulers.hunter_retry_scheduler import _amocrm
    from src.services.core.leads.upsell import UpsellService

    if os.getenv("UPSELL_ENABLED", "1") != "1":
        logger.info("[UPSELL] Disabled by UPSELL_ENABLED")
        return
    await asyncio.sleep(240)
    while True:
        try:
            stats = await UpsellService(_amocrm(), db_pool).run_once()
            if stats.get("created") or stats.get("failed"):
                logger.info("[UPSELL] %s", stats)
        except Exception as e:
            logger.error("[UPSELL] Error: %s", e)
        await asyncio.sleep(_INTERVAL_SECONDS)
