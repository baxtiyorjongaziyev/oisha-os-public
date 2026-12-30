"""Weekly owner-only scheduler for the 15-metric business scorecard."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Optional

from src.services.core.finance.business_scorecard import fetch_and_build_scorecard
from src.services.core.finance.business_scorecard_format import format_scorecard_html

logger = logging.getLogger(__name__)
_CLAIM_DIR = "data/job_claims"


def business_scorecard_due(now: datetime) -> bool:
    """Eligible on Mondays from 09:05 to 09:34 local time (30-min retry window)."""
    return now.weekday() == 0 and (9, 5) <= (now.hour, now.minute) < (9, 35)


def scorecard_month(now: datetime) -> str:
    """Month to report: the closed previous month during days 1-7, else the current one."""
    day = now.replace(day=1) - timedelta(days=1) if now.day <= 7 else now
    return day.strftime("%Y-%m")


def _claim_week(week_key: str) -> bool:
    try:
        os.makedirs(_CLAIM_DIR, exist_ok=True)
        path = os.path.join(_CLAIM_DIR, f"business_scorecard_{week_key}.lock")
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        logger.warning("[SCORECARD] Disk lock unavailable: %s", exc)
        return True


def _release_week(week_key: str) -> None:
    path = os.path.join(_CLAIM_DIR, f"business_scorecard_{week_key}.lock")
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as exc:
        logger.debug("[SCORECARD] Could not remove lock %s: %s", path, exc)


def shared_amocrm_client() -> Any:
    """Shared amoCRM client, or None: the finance part must not depend on the CRM."""
    try:
        from src.controllers.surgical_integration import get_surgical_integration

        return get_surgical_integration().amocrm
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SCORECARD] amoCRM client unavailable: %s", exc)
        return None


async def send_weekly_business_scorecard(
    bot_client: Any = None,
    target_chat_id: Optional[int] = None,
    month: Optional[str] = None,
) -> Optional[str]:
    """Build and send the 15-metric scorecard strictly to the owner chat."""
    from src.settings import settings

    owner_chat = target_chat_id or getattr(settings, "OWNER_ID", None) or getattr(settings, "TELEGRAM_ADMIN_CHAT_ID", None)
    card = await fetch_and_build_scorecard(month=month, amocrm=shared_amocrm_client())
    report_html = format_scorecard_html(card)
    if bot_client and owner_chat:
        await bot_client.send_message(owner_chat, report_html, parse_mode="HTML")
    return report_html


async def business_scorecard_weekly_loop(bot_client: Any) -> None:
    """Background loop sending Monday 09:05 executive 15-metric digest to owner."""
    from src.time_utils import get_local_now

    await asyncio.sleep(95)
    last_sent_week: Optional[str] = None
    while True:
        try:
            now = get_local_now()
            iso = now.isocalendar()
            week_key = f"{iso.year}-W{iso.week:02d}"
            if business_scorecard_due(now) and last_sent_week != week_key:
                if _claim_week(week_key):
                    try:
                        await send_weekly_business_scorecard(bot_client=bot_client, month=scorecard_month(now))
                        last_sent_week = week_key
                    except Exception as exc:
                        _release_week(week_key)
                        logger.error("[SCORECARD] Weekly send failed: %s", exc)
                else:
                    last_sent_week = week_key
                await asyncio.sleep(61)
        except Exception as exc:
            logger.error("[SCORECARD] Loop error: %s", exc)
        await asyncio.sleep(30)
