"""Sotuv guruhiga avtomatik hisobotlar: haftalik/oylik CRM va sotuvchilarning kunlik qoʻngʻiroqlari."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Awaitable, Callable

from src.settings import settings

logger = logging.getLogger("BackgroundMonitor")


async def _send_period(period: str, now: datetime, bot: Any) -> bool:
    from src.schedulers.main_loop.periodic_reports import _default_period_reporter
    from src.services.core.crm.daily_report.models import PeriodType, previous_anchor

    group = settings.CRM_SALES_REPORT_GROUP_ID
    reporter = _default_period_reporter()
    if not group or reporter is None:
        return False
    ptype = PeriodType(period)
    result = await reporter.build(ptype, previous_anchor(ptype, now.date()))
    if not result.fetch_ok:
        return False
    topic = settings.CRM_SALES_REPORT_TOPIC_ID
    await bot.send_message(group, result.telegram_text, **({"message_thread_id": topic} if topic else {}))
    return True


async def _send_seller_calls(now: datetime, db: Any) -> None:
    """Har sotuvchi uchun alohida belgi: bittasiga ketmasa, faqat oʻshanga qayta urinadi."""
    from src.schedulers.remote_staff_checkin_scheduler import get_reps
    from src.schedulers.seller_daily_calls_report import is_enabled, send_seller_daily_call_reports

    if not is_enabled():
        return
    for rep in get_reps():
        async def send(rep: Any = rep) -> bool:
            return bool(await send_seller_daily_call_reports(now, reps=[rep]))

        await _once(db, f"seller_daily_calls:{rep.get('key')}", now, send)


async def _once(db: Any, job: str, now: datetime, send: Callable[[], Awaitable[bool]]) -> None:
    """Kuniga bir marta, server qayta ishga tushsa ham. Yuborilmasa keyingi siklda qayta urinadi."""
    day = now.strftime("%Y-%m-%d")
    if not await db.claim_job_run(job, day):
        return
    sent = False
    try:
        sent = await send()
    except Exception as exc:  # noqa: BLE001 — bitta hisobot xatosi qolganlarini toʻxtatmasin
        logger.error("[GROUP_REPORTS] %s failed: %s", job, type(exc).__name__)
    if not sent:
        await db.release_job_run(job, day)


async def run_group_reports(now: datetime, bot: Any, db: Any) -> None:
    if bot is None or db is None:
        return
    if 9 <= now.hour < 12:
        if now.weekday() == 0:
            await _once(db, "crm_weekly_group_report", now, lambda: _send_period("weekly", now, bot))
        if now.day == 1:
            await _once(db, "crm_monthly_group_report", now, lambda: _send_period("monthly", now, bot))
    if (19, 5) <= (now.hour, now.minute) < (22, 0) and now.weekday() != 6:
        await _send_seller_calls(now, db)
