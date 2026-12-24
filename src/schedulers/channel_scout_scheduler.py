"""Telegram business channel scout background scheduler."""

from __future__ import annotations

import asyncio
import logging

from src.context import app_ctx
from src.time_utils import get_local_now

logger = logging.getLogger("ChannelScoutScheduler")


async def survey_channels(client) -> None:
    """Read public channel metrics only. A comment is not a sales inquiry."""
    from src.services.core.channel_scout import ChannelScout

    if client is None:
        logger.warning("[CHANNEL-SCOUT] Telegram client unavailable")
        return
    scout = ChannelScout(client)
    results = await scout.scan_all_channels(scheduled=True)
    scanned = 0
    for handle, metrics in results.items():
        if metrics.get("recent_posts") is None:
            continue
        scanned += 1
        logger.info("[CHANNEL-SCOUT] public=%s members=%s posts=%s engagement=%s",
                    handle, metrics.get("members"), metrics["recent_posts"], metrics.get("avg_engagement"))
    report = logger.info if scanned else logger.warning
    issue = scout.issues
    report(
        "[CHANNEL-SCOUT] scanned=%d unavailable=%d mode=analytics invalid=%d deferred=%d "
        "restricted=%d network=%d unresolved=%d",
        scanned, len(scout.channels) - scanned, issue["invalid"], issue["deferred"],
        issue["restricted"], issue["network"], issue["unresolved"],
    )


async def channel_scout_loop() -> None:
    """Run once per scheduled slot, including when Telegram temporarily fails."""
    from telethon.errors import FloodWaitError

    await asyncio.sleep(120)
    last_slot = None
    while True:
        now = get_local_now()
        slot = (now.date(), now.hour)
        if now.hour in (10, 14, 18) and now.minute == 0 and slot != last_slot:
            last_slot = slot
            try:
                await survey_channels(app_ctx.client)
            except FloodWaitError as exc:
                logger.warning("[CHANNEL-SCOUT] Telegram cooldown: %ds", exc.seconds)
                await asyncio.sleep(exc.seconds)
            except Exception as exc:  # noqa: BLE001 - keep later slots scheduled
                logger.error("[CHANNEL-SCOUT] Survey failed: %s", type(exc).__name__)
        await asyncio.sleep(30)
