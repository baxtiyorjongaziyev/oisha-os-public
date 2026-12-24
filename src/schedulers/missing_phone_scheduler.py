"""Periodic background scheduler to recover missing deal phones and prompt assigned sellers."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

logger = logging.getLogger("MissingPhoneScheduler")


def _interval_seconds() -> int:
    try:
        minutes = max(10, int(os.getenv("MISSING_PHONE_HUNTER_INTERVAL_MIN", "30")))
    except ValueError:
        minutes = 30
    return minutes * 60


def _gemini_key() -> str:
    try:
        from src.settings import settings

        secret = getattr(settings, "GEMINI_API_KEY", None)
        return secret.get_secret_value() if hasattr(secret, "get_secret_value") else str(secret or "")
    except Exception:
        return ""


async def run_missing_phone_pass_once(bot_runtime: Any = None) -> Any:
    """Execute one scan pass across open amoCRM deals."""
    from src.context import app_ctx
    from src.database_pool import db_pool
    from src.services.core.crm.phone_hunter.scanner import scan_and_enrich_missing_phones
    from src.services.core.crm.tg_amo_bridge.runtime import get_store

    controller = getattr(app_ctx, "msg_controller", None)
    crm = getattr(getattr(controller, "crm", None), "amocrm", None) if controller else None
    if crm is None:
        from src.services.core.crm.amocrm_sync import AmoCRMSync

        crm = AmoCRMSync()

    db = getattr(controller, "db", None) if controller else None
    user_client = getattr(app_ctx, "client", None)
    runtime = bot_runtime or getattr(app_ctx, "bot_runtime", None)

    summary = await scan_and_enrich_missing_phones(
        crm,
        db=db,
        db_pool=db_pool,
        user_client=user_client,
        bot_runtime=runtime,
        bridge_store=get_store(),
        gemini_api_key=_gemini_key(),
    )
    logger.info(
        "[PHONE-HUNTER] checked=%d missing_before=%d recovered=%d seller_prompts=%d general_prompts=%d still_missing=%d",
        summary.checked_open_leads,
        summary.missing_before,
        summary.auto_recovered,
        summary.seller_prompts_sent,
        summary.general_prompts_sent,
        summary.still_missing,
    )
    return summary


async def missing_phone_hunter_loop(bot_runtime: Any = None) -> None:
    """Continuously ensure open amoCRM deals do not stay without a phone number."""
    if os.getenv("MISSING_PHONE_HUNTER_ENABLED", "1").strip().lower() in {"0", "false", "off"}:
        logger.info("[PHONE-HUNTER] Oʻchirilgan (MISSING_PHONE_HUNTER_ENABLED=0)")
        return

    await asyncio.sleep(90)
    interval = _interval_seconds()
    while True:
        try:
            await run_missing_phone_pass_once(bot_runtime=bot_runtime)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[PHONE-HUNTER] Loop xatosi: %s", type(exc).__name__, exc_info=True)
        await asyncio.sleep(interval)
