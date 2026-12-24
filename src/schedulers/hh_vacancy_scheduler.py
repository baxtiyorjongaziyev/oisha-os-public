"""Har kuni (Du–Shan) 09:00 Toshkent: hh.uz dan issiq kompaniyalar roʻyxati egasiga.

Yoqish: `ENABLE_HH_SCOUT=1` va `HH_APP_TOKEN` (dev.hh.ru ilovasi tokeni).
Faqat egasiga hisobot yuboradi; kompaniyalarga hech narsa yozmaydi.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date
from typing import Optional

from src.time_utils import get_local_now

logger = logging.getLogger("HHVacancyScheduler")

RUN_HOUR, RUN_MINUTE = 9, 0


def should_run(now, last_run: Optional[date]) -> bool:
    if now.weekday() >= 6 or last_run == now.date():
        return False
    return (now.hour, now.minute) >= (RUN_HOUR, RUN_MINUTE) and now.hour < 12


async def send_owner(text: str) -> bool:
    from src.settings import settings

    owner_id = getattr(settings, "OWNER_ID", None)
    bot_token = os.environ.get("BOT_TOKEN") or getattr(settings, "BOT_TOKEN", None)
    if hasattr(bot_token, "get_secret_value"):
        bot_token = bot_token.get_secret_value()
    if not owner_id or not bot_token:
        logger.warning("[HH-SCOUT] OWNER_ID yoki BOT_TOKEN yoʻq — yuborilmadi")
        return False
    from telegram import Bot
    from src.services.core.telegram.ai_features.workflows import get_owner_topic_id

    topic_id = get_owner_topic_id("sales")
    kwargs = {"message_thread_id": topic_id} if topic_id else {}
    await Bot(token=bot_token).send_message(
        chat_id=owner_id,
        text=text[:4000],
        parse_mode="HTML",
        disable_web_page_preview=True,
        **kwargs,
    )
    return True


async def run_once() -> bool:
    from src.services.core.leads.hh_vacancy_scout import build_daily_report

    report = await build_daily_report()
    if not report:
        logger.warning("[HH-SCOUT] Hisobot tayyorlanmadi (token yoki hh API xatosi)")
        return False
    return await send_owner(report)


async def hh_vacancy_loop(*, poll_seconds: int = 60) -> None:
    from src.services.core.leads.hh_vacancy_scout import is_enabled

    last_run: Optional[date] = None
    while True:
        try:
            now = get_local_now()
            if is_enabled() and should_run(now, last_run):
                last_run = now.date()
                await run_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[HH-SCOUT] Xato: %s", exc)
        await asyncio.sleep(poll_seconds)
