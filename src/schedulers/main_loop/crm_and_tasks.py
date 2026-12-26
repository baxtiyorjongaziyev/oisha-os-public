"""
CRM stagnation, deadline checking, task alerts, and lead OS cycle execution.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import src.main as m
from src.schedulers.main_loop.helpers import _is_due

logger = logging.getLogger("OishaScheduler")


async def run_stagnation_and_tasks(now: datetime, monitor_fn: Any) -> None:
    from src.services.core.proactive_worker import (
        check_amocrm_stagnation,
        check_airtable_deadlines,
        send_overdue_nudges,
        check_airtable_stagnation,
        check_client_journey_excellence,
    )
    from src.services.core.leads.lead_operating_system import LeadOperatingSystem

    # 1. Stagnatsiya va Deadline tekshirish
    await check_amocrm_stagnation()
    await check_airtable_stagnation()
    await check_client_journey_excellence()
    
    # Filtr funksiya ichida (soat + atomik DB claim). Tashqi minute oynasi
    # olib tashlandi — u ikkinchi scheduler bilan birga takror yuborishga
    # yo'l ochardi. check_airtable_deadlines() o'zi kuniga bir marta ishlaydi.
    await check_airtable_deadlines()

    # AmoCRM task due/overdue alert dispatch (Follow-up topic)
    amocrm_client = bot_rt = db_inst = None
    try:
        from src.services.core.crm.amocrm_task_notifier import AmoCrmTaskNotifier
        from src.context import app_ctx
        from src.main import get_surgical_integration

        amocrm_client = None
        if m.msg_controller and getattr(m.msg_controller, "crm", None):
            amocrm_client = getattr(m.msg_controller.crm, "amocrm", None)
        if not amocrm_client and get_surgical_integration:
            amocrm_client = get_surgical_integration().amocrm

        bot_rt = getattr(app_ctx, "bot_runtime", None) or getattr(m, "bot_runtime", None) or getattr(m, "bot_client", None)
        db_inst = getattr(m.msg_controller, "db", None) if m.msg_controller else None

        if amocrm_client and bot_rt:
            notifier = AmoCrmTaskNotifier(amocrm=amocrm_client, db=db_inst, bot_runtime=bot_rt)
            await notifier.check_and_notify_due_tasks()
    except Exception as task_exc:
        logger.error("[TASK_NOTIFIER] Scheduler task check failed: %s", task_exc)

    # Sotuv voronkasi bosqich SLA (har 15 daqiqada; quiet-hours ichida oʻzi toʻxtaydi)
    try:
        last_sla = getattr(monitor_fn, "_stage_sla_at", None)
        if amocrm_client and bot_rt and (not last_sla or (now - last_sla).total_seconds() >= 900):
            monitor_fn._stage_sla_at = now
            from src.services.core.crm.stage_sla import run_stage_sla
            from src.time_utils import get_local_now

            await run_stage_sla(amocrm_client, db_inst, bot_rt, get_local_now())
    except Exception as sla_exc:
        logger.error("[STAGE_SLA] cycle failed: %s", sla_exc)

    # RNP: kunlik sotuvchi reja/fakt hisoboti + Airtable panel (RNP_HOUR dan keyin, kuniga 1)
    try:
        if amocrm_client and bot_rt:
            from src.services.core.crm.sales_rnp import RNP_HOUR, run_rnp
            from src.time_utils import get_local_now

            local_now = get_local_now()
            if local_now.hour >= RNP_HOUR:
                await run_rnp(amocrm_client, db_inst, bot_rt, local_now)
    except Exception as rnp_exc:
        logger.error("[RNP] daily run failed: %s", rnp_exc)

    # Airtable kirimlari -> amoCRM bitimlari (SYNC_HOUR dan keyin, kuniga 1; default shadow)
    try:
        if amocrm_client and bot_rt:
            from src.services.core.crm.airtable_payment_sync import SYNC_HOUR, run_payment_sync
            from src.time_utils import get_local_now

            local_now = get_local_now()
            if local_now.hour >= SYNC_HOUR:
                await run_payment_sync(amocrm_client, db_inst, bot_rt, local_now)
    except Exception as at_exc:
        logger.error("[AT→AMO] daily sync failed: %s", at_exc)

    # Boshqaruv paneli: boʻlimlar + asoschi raqamlari (PANEL_HOUR dan keyin, kuniga 1)
    try:
        if amocrm_client and bot_rt:
            from src.services.core.owner_panel import PANEL_HOUR, run_panel
            from src.time_utils import get_local_now

            local_now = get_local_now()
            if local_now.hour >= PANEL_HOUR:
                await run_panel(amocrm_client, db_inst, bot_rt, local_now)
    except Exception as panel_exc:
        logger.error("[Panel] daily run failed: %s", panel_exc)

    if m.msg_controller:
        if not hasattr(monitor_fn, "_lead_os"):
            monitor_fn._lead_os = LeadOperatingSystem(
                m.msg_controller, m.msg_controller.db
            )
        last_cycle_at = getattr(monitor_fn, "_lead_cycle_at", None)
        if not last_cycle_at or (now - last_cycle_at).total_seconds() >= 900:
            await monitor_fn._lead_os.review_recent_active_leads(
                limit=12,
                lookback_hours=72,
                execute_actions=True,
            )
            monitor_fn._lead_cycle_at = now

        if any(_is_due(now, h, 0) for h in [10, 14, 18, 22]):
            today_str = now.strftime("%Y-%m-%d")
            job_key = f"lead_reengagement_{now.hour}_{today_str}"
            if not hasattr(monitor_fn, "_sent_jobs"):
                monitor_fn._sent_jobs = set()
            if job_key not in monitor_fn._sent_jobs:
                await monitor_fn._lead_os.run_reengagement_cycle(
                    limit=8
                )
                monitor_fn._sent_jobs.add(job_key)

    # Overdue tasks
    if now.hour == 11 and now.minute < 5:
        await send_overdue_nudges()
