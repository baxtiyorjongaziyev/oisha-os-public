import asyncio
import datetime
import logging
from src.database import Database
from src.services.core.crm.crm_service import CRMService
from src.settings import settings
from src.services.core.enterprise_reporter import EnterpriseReporter
from src.services.core.crm.amocrm_pipeline_config import (
    FARMER_PIPELINE_ID,
    LEGACY_CLOSER_PIPELINE_ID,
    SALES_PIPELINE_ID,
)

logger = logging.getLogger(__name__)


class WorkflowManager:
    def __init__(self, db: Database, crm: CRMService, client=None):
        self.db = db
        self.crm = crm
        self.client = client
        self.reporter = EnterpriseReporter(
            db, crm
        )  # Lazy init or passing actual CRMService is better

        # Pipeline to Role Mapping
        self.PIPELINE_ROLE_MAP = {
            SALES_PIPELINE_ID: "sales",
            LEGACY_CLOSER_PIPELINE_ID: "sales",  # Legacy only; active leads migrate out.
            FARMER_PIPELINE_ID: "pm",  # Farmer delivery + final payment flow.
            10427390: "qa",  # Sifat Nazorati (Butun jamoa)
        }

    async def sync_workflow_assignments(self):
        """
        AmoCRM dagi lidlarni tekshirib, ularni tegishli xodimlarga avtomatik biriktirish.
        """
        logger.info("[WORKFLOW] Checking for lead re-assignments...")

        leads = self.crm.amocrm.get_leads_detailed()
        if not leads:
            return

        for lead in leads:
            lead.get("id")
            pipeline_id = lead.get("pipeline_id")
            lead.get("responsible_user_id")

            target_role = self.PIPELINE_ROLE_MAP.get(pipeline_id)
            if not target_role:
                continue

            # Agar Sifat Nazorati bo'lsa, butun jamoaga xabar beramiz
            if target_role == "qa":
                # Maxsus mantiq: Faqat bir marta xabar berish (DB orqali tekshirish mumkin)
                continue

            # Role dagi xodimni topish
            team_member = await self.db.get_user_by_role(target_role)
            if not team_member:
                logger.warning(
                    f"[WORKFLOW] No team member found for role: {target_role}"
                )
                continue

            # Agar hozirgi mas'ul shaxs AmoCRM da botning admini bo'lsa (yoki noto'g'ri bo'lsa)
            # va bizda bu role uchun xodim bo'lsa, yangilaymiz.
            # Eslatma: AmoCRM User ID va Telegram User ID farq qiladi.
            # Hozircha Telegram orqali xabar berishni ustuvor qilamiz.

            await self.notify_assignment(team_member["user_id"], lead)

    async def notify_assignment(self, tg_user_id: int, lead: dict):
        """
        Xodimga Telegram orqali yangi lid haqida xabar berish.
        """
        if not self.client:
            return

        lead_id = lead.get("id")
        lead_name = lead.get("name", "Nomsiz Lid")
        price = lead.get("price", 0)

        # AmoCRM linkini yaratish
        amocrm_link = (
            f"https://{settings.AMOCRM_SUBDOMAIN}.amocrm.ru/leads/detail/{lead_id}"
        )

        message = (
            f"👸 **Oisha-OS: Yangi Topshiriq!** 👸\n\n"
            f"🔹 **Lid:** {lead_name}\n"
            f"🔹 **Byudjet:** {price} $\n"
            f"🔹 **Holat:** {lead.get('status_id')}\n\n"
            f"🔗 [AmoCRM-da ko'rish]({amocrm_link})\n\n"
            f"✅ Iltimos, mijoz bilan bog'laning va jarayonni davom ettiring!"
        )

        try:
            # Avval bu lid uchun xabar yuborilganini tekshirish (Double notification oldini olish)
            # Hozircha oddiy yuboramiz.
            await self.client.send_message(tg_user_id, message)
            logger.info(
                f"[WORKFLOW] Notification sent to {tg_user_id} for lead {lead_id}"
            )
        except Exception as e:
            logger.error(f"[WORKFLOW NOTIFY ERROR] {e}")

    async def check_airtable_reminders(self):
        """Airtable-dagi loyihalarni monitoring qilish va PMga eslatma yuborish."""
        logger.info("[WORKFLOW] Airtable monitoringi boshlandi... 👸🛡️")

        from src.services.core.airtable_sync import AirtableSync
        from src.services.core.project_notifications import project_destination

        at_sync = AirtableSync(table_name="Projects")
        records = at_sync.get_projects()

        if not records:
            return

        try:
            group_id, topic_id = project_destination()
        except ValueError:
            logger.error("[WORKFLOW] Invalid projects group")
            return
        reply = {"reply_to": topic_id} if topic_id else {}

        for record in records:
            fields = record.get("fields", {})
            # Limit name lookup to mapped fields so a stage cannot become the name.
            names = {key: fields[key] for key in AirtableSync.FIELD_MAP["project_name"] if key in fields}
            project_name = AirtableSync._get_field(names, "project_name")
            stage = AirtableSync._get_field(fields, "stage")
            manager = AirtableSync._get_field(fields, "manager")
            if not manager or not all(isinstance(v, str) and v.strip() for v in (project_name, stage)):
                continue

            if stage not in AirtableSync.DONE_STAGES and stage.lower() not in ["done", "yakunlandi", "arxiv"]:
                responsible = AirtableSync.resolve_pm_name(manager)
                message = (
                    "❗ **LOYIHA ESLATMASI**\n\n"
                    f"📁 **Loyiha:** {project_name}\n"
                    f"🔄 **Bosqich:** {stage}\n"
                    f"👤 **Masʼul:** {responsible}\n\n"
                    "Loyihani yakunlash uchun keyingi qadam va muddatni yozing."
                )

                try:
                    await self.client.send_message(group_id, message, **reply)
                    logger.info(f"[WORKFLOW] Group reminder sent for: {project_name}")
                except Exception as e:
                    logger.error(f"[WORKFLOW] Group send error: {e}")

                # Bir oz kutib keyingisiga o'tish (rate limit)
                await asyncio.sleep(3)

    async def check_periodic_schedules(self):
        """Har kuni 09:00 (Reja) va 18:00 (Natija) da xabar yuborish va intizomni tekshirish."""
        now = datetime.datetime.now()

        # Shanba/Yakshanba - dam olish (lekin Boss xohlasa yoqish mumkin)
        if now.weekday() >= 5:
            return

        today_date = now.strftime("%Y-%m-%d")
        hour = now.hour
        minute = now.minute

        # 1. MORNING PLAN REQUEST (09:00 - 09:15)
        if hour == 9 and 0 <= minute <= 15:
            job_name = "morning_plan_request"
            if not await self.db.is_job_run(job_name, today_date):
                logger.info(f"[WORKFLOW] Requesting morning plans for {today_date}")
                members = await self.db.get_team_roles()  # Barcha jamoa a'zolari

                msg = "☀️ **Xayrli tong, Princess Safety jamoasi!** 👸🛡️\n\n"
                msg += f"Bugun: **{today_date}**\n\n"
                msg += "Tizim bo'yicha barcha pozitsiya egalaridan **Kunlik Reja** kutilyapti:\n"

                for m in members:
                    mention = f"@{m['username']}" if m.get("username") else m["name"]
                    msg += f"🔹 {mention} ({m['role']})\n"

                msg += "\n⚠️ *Iltimos, rejalaringizni shu guruhga yozing!*"

                if settings.CRM_GROUP_ID:
                    await self.client.send_message(settings.CRM_GROUP_ID, msg)
                    await self.db.mark_job_run(job_name, today_date)

        # 2. EVENING RESULT CHECK (18:00 - 18:30)
        if hour == 18 and 0 <= minute <= 30:
            job_name = "evening_result_request"
            if not await self.db.is_job_run(job_name, today_date):
                logger.info(f"[WORKFLOW] Checking evening results for {today_date}")

                msg = "🌙 **Kechki Hisobot Vaqti Keldi!** 👸🛡️\n\n"
                msg += "Bugun nima ishlar qilindi? Barcha pozitsiya egalari natijalarni yozishi shart:\n"
                # The old "who wrote a plan" line read team_hub, whose bare
                # `from database import` crashed this whole loop tick (and the
                # stagnation alert after it). Nothing writes morning_plan rows.
                msg += "\n🚀 *Natijalarni kutyapman!*"

                if settings.CRM_GROUP_ID:
                    await self.client.send_message(settings.CRM_GROUP_ID, msg)
                    await self.db.mark_job_run(job_name, today_date)

    async def workflow_monitor_loop(self):
        """Barcha monitoring vazifalarini ishga tushirish."""
        logger.info("[WORKFLOW] Monitoring loop ishga tushdi... 👸🛡️")
        while True:
            try:
                # 1. AmoCRM re-assignments (Existing logic)
                await self.sync_workflow_assignments()

                # 2. Airtable reminders (Existing logic)
                await self.check_airtable_reminders()

                # 3. Scheduled reports (09:00 / 20:00)
                await self.check_periodic_schedules()

                # 4. New Enterprise Proactive Audit
                # Check for stagnant leads
                stagnant_alert = await self.reporter.get_stagnant_leads_alert()
                if stagnant_alert:
                    group_id = settings.STAGNATION_GROUP_ID or settings.CRM_GROUP_ID
                    thread_id = settings.STAGNATION_TOPIC_ID
                    if thread_id is None:
                        thread_id = settings.TOPIC_CRM_ID
                    if group_id:
                        await self.client.send_message(
                            group_id, stagnant_alert, reply_to=thread_id
                        )
                        logger.info(f"[WORKFLOW] Stagnation alert sent to group {group_id}, thread {thread_id}.")

            except Exception as e:
                logger.error(f"[WORKFLOW LOOP ERROR] {e}")

            # Workflow interval (typically 1 hour for these audits)
            interval = getattr(settings, "WORKFLOW_INTERVAL", 600)
            await asyncio.sleep(interval)
