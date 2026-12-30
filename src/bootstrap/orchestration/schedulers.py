"""
Background discipline and reporting schedulers.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from src.private_identity import real_id
from src.settings import settings

logger = logging.getLogger("OishaBootstrap")
_BACKGROUND_TASKS: set = set()
_FROG_ASSISTANT_GROUP_ID = real_id(-1009000001002)  # Biznes asisstant, never the sales group.


def _spawn(coro: Any, name: str) -> asyncio.Task:
    task = asyncio.create_task(coro, name=name)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


def _spawn_core_loops(bot_runtime: Any) -> None:
    from src.schedulers.crm_discipline_scheduler import (
        crm_capacity_archiver_loop,
        crm_discipline_loop,
        stage_task_closer_loop,
    )
    _spawn(crm_discipline_loop(), "crm_discipline_loop")
    _spawn(crm_capacity_archiver_loop(), "crm_capacity_archiver_loop")
    _spawn(stage_task_closer_loop(), "stage_task_closer_loop")
    from src.schedulers.phone_plus_fixer_scheduler import phone_plus_fixer_loop
    _spawn(phone_plus_fixer_loop(), "phone_plus_fixer_loop")
    if os.getenv("ENABLE_AI_AUTOPILOT", "").strip().lower() in {"1", "true", "yes", "on"}:
        from src.schedulers.ai_autopilot_scheduler import ai_autopilot_loop
        _spawn(ai_autopilot_loop(), "ai_autopilot_loop")
    else:
        logger.info("[AUTOPILOT] Disabled by default; analysis remains manual.")

    from src.schedulers.frog_scheduler import daily_frog_loop
    _spawn(daily_frog_loop(bot_runtime, _FROG_ASSISTANT_GROUP_ID), "daily_frog_loop")
    from src.schedulers.channel_scout_scheduler import channel_scout_loop
    _spawn(channel_scout_loop(), "channel_scout_loop")
    from src.schedulers.academy_watch import academy_watch_loop
    _spawn(academy_watch_loop(), "academy_watch_loop")
    from src.services.core.oisha_mood.finder import mood_gif_loop
    _spawn(mood_gif_loop(), "mood_gif_loop")
    from src.schedulers.hunter_retry_scheduler import hunter_retry_loop
    _spawn(hunter_retry_loop(), "hunter_retry_loop")
    from src.schedulers.upsell_scheduler import upsell_loop
    _spawn(upsell_loop(), "upsell_loop")
    from src.schedulers.lead_follow_up_scheduler import lead_follow_up_loop
    _spawn(lead_follow_up_loop(), "lead_follow_up_loop")
    from src.services.core.leads.ready_leads import ready_leads_loop
    _spawn(ready_leads_loop(), "ready_leads_loop")
    from src.services.core.leads.owner_claim import run as owner_claim_loop
    _spawn(owner_claim_loop(), "owner_claim_loop")
    from src.services.core.business_reply.handoff import handoff_loop
    _spawn(handoff_loop(), "biz_handoff_loop")
    from src.schedulers.chat_manager_scheduler import chat_manager_extract_loop
    _spawn(chat_manager_extract_loop(), "chat_manager_extract_loop")
    from src.schedulers.chat_manager_scheduler import direct_intake_loop
    _spawn(direct_intake_loop(), "direct_intake_loop")
    from src.services.core.instagram.crm_reply import loop as crm_reply_loop
    _spawn(crm_reply_loop(), "instagram_crm_reply_loop")
    from src.schedulers.attendance_summary_scheduler import attendance_summary_loop
    _spawn(attendance_summary_loop(), "attendance_summary_loop")
    from src.schedulers.lunch_return_scheduler import lunch_return_loop
    _spawn(lunch_return_loop(), "lunch_return_loop")
    from src.schedulers.presence_chat_scheduler import presence_chat_loop
    _spawn(presence_chat_loop(bot_runtime), "presence_chat_loop")
    from src.services.core.sales_reminders import sales_reminder_loop
    _spawn(sales_reminder_loop(), "sales_reminder_loop")


def _spawn_social_and_media_loops(bot_runtime: Any) -> None:
    from src.schedulers.card_payment_watch_scheduler import card_payment_watch_loop
    _spawn(card_payment_watch_loop(bot_runtime), "card_payment_watch_loop")
    from src.schedulers.sales_copilot_scheduler import sales_copilot_loop
    _spawn(sales_copilot_loop(bot_runtime), "sales_copilot_loop")
    from src.schedulers.instagram_weekly_reporter import instagram_weekly_report_loop
    _spawn(instagram_weekly_report_loop(bot_runtime, settings.TEAM_GROUP_ID), "instagram_weekly_report_loop")
    from src.schedulers.airtable_missing_fields_scheduler import airtable_missing_fields_loop
    _spawn(airtable_missing_fields_loop(bot_runtime, settings.TEAM_GROUP_ID), "airtable_missing_fields_loop")
    from src.schedulers.meta_health_scheduler import meta_health_check_loop
    _spawn(meta_health_check_loop(bot_runtime), "meta_health_check_loop")
    from src.services.core.instagram.keyword_queue import loop as instagram_keyword_loop
    _spawn(instagram_keyword_loop(), "instagram_keyword_loop")
    try:
        from src.schedulers.instagram_comment_backfill_scheduler import (
            instagram_comment_backfill_loop,
        )
        _ig_db = getattr(bot_runtime, "db", None) or getattr(bot_runtime, "db_instance", None)
        _spawn(instagram_comment_backfill_loop(_ig_db), "instagram_comment_backfill_loop")
    except ImportError as exc:
        logger.warning("[IG-BACKFILL] Comment backfill loop unavailable: %s", exc)

    try:
        from src.schedulers.youtube_comment_backfill_scheduler import (
            youtube_comment_backfill_loop,
        )
        _spawn(youtube_comment_backfill_loop(), "youtube_comment_backfill_loop")
    except ImportError as exc:
        logger.warning("[YT-BACKFILL] YouTube comment loop unavailable: %s", exc)

    try:
        from src.schedulers.call_analysis_scheduler import call_analysis_loop
        _spawn(call_analysis_loop(), "call_analysis_loop")
    except ImportError as exc:
        logger.warning("[CALL-SCHEDULER] Call analysis loop unavailable: %s", exc)

    try:
        from src.schedulers.cloud_brain_synthesizer import brain_synthesizer_loop
        _spawn(brain_synthesizer_loop(bot_runtime, settings.OWNER_ID), "cloud_brain_synthesizer_loop")
    except ImportError as exc:
        logger.warning("[BRAIN] Cloud synthesizer unavailable: %s", exc)

    try:
        from src.schedulers.training_advice_scheduler import training_advice_loop
        _spawn(training_advice_loop(), "training_advice_loop")
    except ImportError as exc:
        logger.warning("[TRAINING-ADVICE] Daily advice loop unavailable: %s", exc)


def _spawn_insights_and_leadgen_loops(bot_runtime: Any) -> None:
    try:
        from src.schedulers.rop_scheduler import start_rop_schedulers
        start_rop_schedulers(bot_runtime)
    except ImportError as exc:
        logger.warning("[ROP] scheduler unavailable: %s", exc)

    try:
        from src.schedulers.daily_insights_scheduler import (
            daily_insights_loop,
            sales_intel_loop,
        )
        _spawn(daily_insights_loop(bot_runtime), "daily_insights_loop")
        _spawn(sales_intel_loop(bot_runtime), "sales_intel_loop")
    except ImportError as exc:
        logger.warning("[INSIGHTS] scheduler unavailable: %s", exc)

    standalone_leadgen = (
        os.getenv("STANDALONE_LEADGEN_WORKER", "").strip().lower() in {"1", "true", "yes"}
        or getattr(settings, "STANDALONE_LEADGEN_WORKER", False)
        or os.path.exists("/etc/systemd/system/oisha-leads.service")
    )
    if standalone_leadgen:
        logger.info("[META LEADGEN] Ingestion & watchdog delegated to dedicated standalone worker.")
    else:
        try:
            from src.schedulers.meta_leadgen_scheduler import meta_leadgen_loop
            _spawn(meta_leadgen_loop(), "meta_leadgen_loop")
        except ImportError as exc:
            logger.warning("[META LEADGEN] scheduler unavailable: %s", exc)

        try:
            from src.schedulers.leadgen_status_reporter import (
                leadgen_watchdog_and_reporter_loop,
            )
            _spawn(leadgen_watchdog_and_reporter_loop(), "leadgen_watchdog_loop")
        except ImportError as exc:
            logger.warning("[LEADGEN WATCHDOG] reporter unavailable: %s", exc)

    try:
        from src.schedulers.unowned_lead_alert import unowned_lead_alert_loop
        _spawn(unowned_lead_alert_loop(), "unowned_lead_alert_loop")
    except ImportError as exc:
        logger.warning("[UNOWNED LEAD] scheduler unavailable: %s", exc)

    try:
        from src.schedulers.speed_to_lead import speed_to_lead_loop
        _spawn(speed_to_lead_loop(), "speed_to_lead_loop")
    except ImportError as exc:
        logger.warning("[SPEED-TO-LEAD] scheduler unavailable: %s", exc)


def _spawn_attribution_and_team_loops(bot_runtime: Any) -> None:
    try:
        from src.schedulers.marketing_attribution_scheduler import (
            marketing_attribution_loop,
        )
        _spawn(marketing_attribution_loop(), "marketing_attribution_loop")
    except ImportError as exc:
        logger.warning("[ADS ATTRIBUTION] scheduler unavailable: %s", exc)

    try:
        from src.services.core.finance.income_supervisor import income_supervisor_loop
        _spawn(income_supervisor_loop(), "income_supervisor_loop")
    except ImportError as exc:
        logger.warning("[INCOME SUPERVISOR] scheduler unavailable: %s", exc)

    try:
        from src.schedulers.jamoa_ritm_scheduler import jamoa_ritm_loop
        _spawn(jamoa_ritm_loop(bot_runtime), "jamoa_ritm_loop")
    except ImportError as exc:
        logger.warning("[JAMOA-RITM] scheduler unavailable: %s", exc)

    try:
        from src.schedulers.business_scorecard_scheduler import (
            business_scorecard_weekly_loop,
        )
        _spawn(business_scorecard_weekly_loop(bot_runtime), "business_scorecard_weekly_loop")
    except ImportError as exc:
        logger.warning("[SCORECARD] weekly scheduler unavailable: %s", exc)

    # Takroriy ish detektori: bitta detektor — systematizer/repetition_advisor.py
    # (BackgroundMonitor orqali, 10:30). Jamoa transkripti va tasks manbalari unga
    # qoʻshilgan; alohida repeat_work loop olib tashlandi (ikki marta yubormaslik uchun).

    try:
        from src.schedulers.team_negotiation_scheduler import start_team_negotiation_loop
        start_team_negotiation_loop(bot_runtime)
    except ImportError as exc:
        logger.warning("[NEGOTIATION] scheduler unavailable: %s", exc)

    # Soatlik guruh check-in oʻchirilgan; oʻrniga kunlik "eng muhim ish" kun tartibi.
    try:
        from src.schedulers.daily_priority_checkin import daily_priority_checkin_loop
        _spawn(daily_priority_checkin_loop(bot_runtime), "daily_priority_checkin_loop")
    except ImportError as exc:
        logger.warning("[DAILY] scheduler unavailable: %s", exc)


def _spawn_ops_and_menu_loops(bot_runtime: Any) -> None:
    try:
        from src.context import app_ctx
        from src.schedulers.community_sync_scheduler import community_sync_loop, register

        register(app_ctx)
        _spawn(community_sync_loop(app_ctx), "community_sync_loop")
    except ImportError as exc:
        logger.warning("[COMMUNITY_SYNC] scheduler unavailable: %s", exc)
    try:
        from src.schedulers.hh_vacancy_scheduler import hh_vacancy_loop
        _spawn(hh_vacancy_loop(), "hh_vacancy_loop")
    except ImportError as exc:
        logger.warning("[HH-SCOUT] scheduler unavailable: %s", exc)
    try:
        from src.schedulers.juma_greeting_scheduler import juma_greeting_loop
        _spawn(juma_greeting_loop(bot_runtime), "juma_greeting_loop")
    except ImportError as exc:
        logger.warning("[JUMA] scheduler unavailable: %s", exc)
    try:
        from src.schedulers.cockpit_autopilot_scheduler import (
            start_cockpit_autopilot_scheduler,
        )
        start_cockpit_autopilot_scheduler(bot_runtime)
    except ImportError as exc:
        logger.warning("COCKPIT AUTOPILOT scheduler unavailable: %s", exc)

    try:
        from src.schedulers.missing_phone_scheduler import missing_phone_hunter_loop
        _spawn(missing_phone_hunter_loop(bot_runtime), "missing_phone_hunter_loop")
    except ImportError as exc:
        logger.warning("[PHONE-HUNTER] scheduler unavailable: %s", exc)

    try:
        from src.handlers.metasell_menu import configure_telegram_menu_button
        _spawn(configure_telegram_menu_button(), "configure_telegram_menu_button")
    except (ImportError, RuntimeError, OSError) as exc:
        logger.debug("[TELEGRAM MENU] configuration skipped: %s", exc)


def start_background_schedulers(bot_runtime: Any) -> None:
    if settings.RUN_USERBOT_ONLY:
        return
    _spawn_core_loops(bot_runtime)
    _spawn_social_and_media_loops(bot_runtime)
    _spawn_insights_and_leadgen_loops(bot_runtime)
    _spawn_attribution_and_team_loops(bot_runtime)
    _spawn_ops_and_menu_loops(bot_runtime)
