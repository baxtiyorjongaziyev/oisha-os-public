"""
CRM and task scheduling jobs mixin for background monitor.
"""
from __future__ import annotations

import logging
from datetime import datetime


logger = logging.getLogger("BackgroundMonitor")


class JobsCrmMixin:
    """CRM, stagnation, deadline, and daily/weekly report jobs."""

    async def _job_check_stagnation_and_deadlines(self) -> None:
        from src.services.core.proactive_worker import (
            check_amocrm_stagnation,
            check_airtable_deadlines,
            check_airtable_stagnation,
            check_client_journey_excellence,
        )

        await check_amocrm_stagnation()
        await check_airtable_stagnation()
        await check_client_journey_excellence()
        
        # Filtr funksiya ichida (soat + atomik DB claim). Tashqi minute oynasi
        # olib tashlandi — u main_loop scheduler bilan birga takror yuborishga
        # yo'l ochardi. check_airtable_deadlines() o'zi kuniga bir marta ishlaydi.
        await check_airtable_deadlines()

    async def _job_check_amocrm_due_tasks(self) -> None:
        """AmoCRM da muddati kelgan va kechikkan vazifalarni guruh follow-up mavzusiga yo'llash."""
        try:
            from src.services.core.crm.amocrm_task_notifier import AmoCrmTaskNotifier

            amocrm_client = self._get_amocrm_client()
            if amocrm_client and self.bot_client:
                notifier = AmoCrmTaskNotifier(
                    amocrm=amocrm_client,
                    db=self._get_db(),
                    bot_runtime=self.bot_client,
                )
                await notifier.check_and_notify_due_tasks()
        except Exception as exc:
            logger.error("[TASK_NOTIFIER] Error checking due tasks: %s", exc)

    async def _job_owner_panel(self, now: datetime) -> None:
        """Boshqaruv paneli: Airtable jadvali va asoschi raqamlari (kuniga bir marta)."""
        try:
            from src.services.core.owner_panel import PANEL_HOUR, run_panel

            amocrm_client = self._get_amocrm_client()
            if now.hour >= PANEL_HOUR and amocrm_client and self.bot_client:
                await run_panel(amocrm_client, self._get_db(), self.bot_client, now)
        except Exception as exc:
            logger.error("[PANEL] daily run failed: %s", exc)

    async def _job_sales_previews(self, now: datetime) -> None:
        """Sotuvchilar reja/fakti va kirim -> amoCRM solishtiruvi: xabar faqat egaga, RNP Airtable jadvali yangilanadi.

        Env da "live" boʻlsa ham shadow ishlaydi: guruhga yozish va amoCRM ni oʻzgartirish
        egasi natijani koʻrib tasdiqlagandan keyin alohida oʻzgartirish bilan yoqiladi.
        """
        from src.services.core.crm import airtable_payment_sync, sales_rnp

        amocrm_client = self._get_amocrm_client()
        if not (amocrm_client and self.bot_client):
            return
        for tag, module, hour, run in (
            ("RNP", sales_rnp, sales_rnp.RNP_HOUR, sales_rnp.run_rnp),
            ("PAYMENT_SYNC", airtable_payment_sync, airtable_payment_sync.SYNC_HOUR, airtable_payment_sync.run_payment_sync),
        ):
            if now.hour < hour or module.get_mode() == "off":
                continue
            try:
                await run(amocrm_client, self._get_db(), self.bot_client, now, mode="shadow")
            except Exception as exc:
                logger.error("[%s] daily preview failed: %s", tag, type(exc).__name__)

    async def _job_group_reports(self, now: datetime) -> None:
        """Haftalik/oylik CRM hisoboti va sotuvchilar qoʻngʻiroqlari (sotuv guruhi)."""
        try:
            from src.schedulers.bg_monitor.group_reports import run_group_reports

            await run_group_reports(now, self.bot_client, self._get_db())
        except Exception as exc:
            logger.error("[GROUP_REPORTS] Error: %s", exc)

    async def _job_name_check_digest(self, now: datetime) -> None:
        """Kappanboyga javob kutayotgan nom tekshiruvlari roʻyxati (09:30, kuniga bir marta)."""
        try:
            from src.services.core.name_checks.job import run_name_check_digest

            await run_name_check_digest(now=now, userbot=self.client, bot=self.bot_client, db=self._get_db())
        except Exception as exc:
            logger.error("[NAME_CHECK] Error: %s", exc)

    async def _job_tekshiruv_intro(self, now: datetime) -> None:
        """Sotuvchilarga #tekshiruv yoʻriqnomasi (bir marta, 10:00–18:59 oraligʻida yuborilguncha)."""
        try:
            from src.services.core.name_checks.coach import run_intro

            await run_intro(now=now, bot=self.bot_client, db=self._get_db())
        except Exception as exc:
            logger.error("[TEKSHIRUV_COACH] Error: %s", exc)

    async def _job_tekshiruv_poll(self, now: datetime) -> None:
        """Userbot ulanmagan boʻlsa Sotuv guruhini Telegram MCP orqali kuzatib, #tekshiruv eslatadi."""
        try:
            from src.services.core.name_checks.coach import poll_sales_group
            from src.services.core.name_checks.group_watch import poll_tekshiruv_group

            await poll_sales_group(now=now, userbot=self.client, bot=self.bot_client, db=self._get_db())
            await poll_tekshiruv_group(now=now, userbot=self.client, bot=self.bot_client, db=self._get_db())
        except Exception as exc:
            logger.error("[TEKSHIRUV_COACH] poll error: %s", exc)

    async def _job_lead_os_cycle(self, now: datetime) -> None:
        from src.services.core.leads.lead_operating_system import LeadOperatingSystem

        if not self.msg_controller:
            return

        if self._lead_os is None:
            self._lead_os = LeadOperatingSystem(
                self.msg_controller, self.msg_controller.db
            )

        if not self._lead_cycle_at or (now - self._lead_cycle_at).total_seconds() >= 900:
            await self._lead_os.review_recent_active_leads(
                limit=12, lookback_hours=72, execute_actions=True
            )
            self._lead_cycle_at = now

        if now.hour in [10, 14, 18, 22] and now.minute == 0:
            key = self._hour_key("lead_reengagement", now)
            if not self._already_sent(key):
                await self._lead_os.run_reengagement_cycle(limit=8)
                self._mark_sent(key)

    async def _job_overdue_nudges(self, now: datetime) -> None:
        from src.services.core.proactive_worker import send_overdue_nudges

        key = self._job_key("overdue_nudges", now)
        if not self._already_sent(key):
            await send_overdue_nudges()
            self._mark_sent(key)

    async def _job_status_notify(self, now: datetime) -> None:
        from src.schedulers.bg_monitor.helpers import (
            _env_enabled,
            check_system_status_alert,
        )

        key = self._hour_key("status_notify", now)
        if not self._already_sent(key):
            alert = await check_system_status_alert(
                include_ok=_env_enabled("STATUS_NOTIFY_OK", default=False)
            )
            if alert:
                from src.services.core.telegram.telegram_ai_features import (
                    get_owner_topic_id,
                )

                await self._notify_admin(
                    alert,
                    parse_mode="HTML",
                    message_thread_id=get_owner_topic_id("system"),
                )
            self._mark_sent(key)

    async def _job_juma_notifier(self, now: datetime) -> None:
        key = self._job_key("juma_notifier", now)
        if not self._already_sent(key):
            try:
                if self.juma_notifier:
                    await self.juma_notifier.check_and_send()
                    logger.info("[SCHEDULE] JumaNotifier sent.")
                else:
                    logger.warning("[SCHEDULE] JumaNotifier not initialized, skipping.")
            except Exception as exc:
                logger.error("[SCHEDULE][JUMA] Error: %s", exc)
            self._mark_sent(key)

    async def _job_surgical_missions(self, now: datetime) -> None:
        key = self._job_key("surgical_missions", now)
        if not self._already_sent(key):
            try:
                from src.services.core.mission_control import MissionControl

                mc = MissionControl(db=self.msg_controller.db if self.msg_controller else None)
                managers = await mc.get_manager_list()
                if managers:
                    await mc.distribute_missions(managers)
                    logger.info("[SCHEDULE] Surgical Missions distributed to %d managers.", len(managers))
                else:
                    logger.warning("[SCHEDULE] No managers found for mission distribution.")
            except Exception as exc:
                logger.error("[SCHEDULE][MISSIONS] Error: %s", exc)
            self._mark_sent(key)

    async def _job_daily_report(self, now: datetime) -> None:
        key = self._job_key("daily_report", now)
        if not self._already_sent(key):
            try:
                if self.msg_controller:
                    report = await self.msg_controller.enterprise_reporter.get_daily_efficiency_report()
                    if report:
                        report_html = f"📊 <b>KUNLIK HISOBOT</b>\n\n{report}"
                        fin_group = getattr(self.settings, "HISOBCHI_FINANCE_GROUP_ID", None) if self.settings else None
                        pnl_topic = getattr(self.settings, "HISOBCHI_PNL_TOPIC_ID", None) if self.settings else None
                        delivered = False
                        if fin_group:
                            send_kwargs = {"parse_mode": "html"}
                            if pnl_topic:
                                send_kwargs["reply_to"] = pnl_topic
                            if self.bot_client:
                                try:
                                    bot_kwargs = {"parse_mode": "html"}
                                    if pnl_topic:
                                        bot_kwargs["message_thread_id"] = pnl_topic
                                    await self.bot_client.send_message(fin_group, report_html, **bot_kwargs)
                                    delivered = True
                                    logger.info("[SCHEDULE] Daily EnterpriseReport sent via bot.")
                                except Exception as b_exc:
                                    logger.warning("[SCHEDULE][REPORT] bot_client failed: %s", b_exc)
                            if not delivered:
                                await self._notify_admin(report_html, parse_mode="html")
                        else:
                            await self._notify_admin(report_html, parse_mode="html")
                            logger.info("[SCHEDULE] Daily EnterpriseReport sent to admin.")
            except Exception as exc:
                logger.error("[SCHEDULE][REPORT] Error: %s", exc)
            self._mark_sent(key)

    async def _job_stagnation_alert(self, now: datetime) -> None:
        key = self._hour_key("stagnation_alert", now)
        if not self._already_sent(key):
            try:
                if self.msg_controller:
                    alert = await self.msg_controller.enterprise_reporter.get_stagnant_leads_alert()
                    if alert:
                        target_group = self.settings.STAGNATION_GROUP_ID if self.settings else None
                        target_topic = self.settings.STAGNATION_TOPIC_ID if self.settings else None
                        delivered = False
                        if target_group:
                            if self.bot_client:
                                try:
                                    bot_kwargs = {}
                                    if target_topic:
                                        bot_kwargs["message_thread_id"] = target_topic
                                    await self.bot_client.send_message(target_group, alert, **bot_kwargs)
                                    delivered = True
                                    logger.info("[SCHEDULE] Stagnation alert sent to group %s via bot.", target_group)
                                except Exception as b_exc:
                                    logger.warning("[SCHEDULE][STAGNATION] bot_client failed: %s", b_exc)
                            if not delivered:
                                await self._notify_admin(alert)
                        else:
                            await self._notify_admin(alert)
                            logger.info("[SCHEDULE] Stagnation alert sent to admin.")
            except Exception as exc:
                logger.error("[SCHEDULE][STAGNATION] Error: %s", exc)
            self._mark_sent(key)
