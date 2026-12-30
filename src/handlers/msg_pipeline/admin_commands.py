"""
Admin commands and checkpoint advancement pipeline handler.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any


logger = logging.getLogger("OishaMsgPipeline")


async def advance_checkpoint(event, msg_controller) -> None:
    """Per-chat checkpoint'ni advance qilish — boot_catchup uchun."""
    try:
        chat_id = getattr(event, "chat_id", None)
        msg_id = getattr(getattr(event, "message", None), "id", None) or getattr(event, "id", None)
        if chat_id and msg_id and msg_controller is not None:
            await msg_controller.db.update_chat_checkpoint(chat_id, msg_id)
    except Exception as exc:
        logger.debug("[CHECKPOINT] update skipped: %s", exc)


async def _handle_voice_commands(event: Any, text: str) -> bool:
    if text.startswith("/voice_approve"):
        from src.api_server import approve_voice_call
        parts = text.split()
        if len(parts) != 2:
            await event.respond("Foydalanish: /voice_approve <lead_id>")
            return True
        ok = await approve_voice_call(parts[1])
        await event.respond("✅ Voice Agent chaqiruvi tasdiqlandi va navbatga qo'yildi." if ok else "⚠️ Bu lead uchun kutilayotgan chaqiruv topilmadi.")
        return True

    if text.startswith("/voice_reject"):
        from src.api_server import reject_voice_call
        parts = text.split()
        if len(parts) != 2:
            await event.respond("Foydalanish: /voice_reject <lead_id>")
            return True
        ok = await reject_voice_call(parts[1])
        await event.respond("🚫 Voice Agent chaqiruvi rad etildi." if ok else "⚠️ Bu lead uchun kutilayotgan chaqiruv topilmadi.")
        return True
    return False


async def _handle_sync_and_scraper(event: Any, text: str, client: Any, lead_scraper: Any, group_id: Any, topic_id: Any) -> bool:
    if text == "/sync_backlog":
        await event.respond("👸 Oisha-OS: O'tmishdagi (Backlog) xabarlarni skanerlashni boshladim... 👸🛡️")
        if lead_scraper:
            asyncio.create_task(lead_scraper.sync_topic_to_contacts(client=client, group_id=group_id, topic_id=topic_id, limit=50))
        return True
    if text == "/force_sync_all":
        await event.respond("👸 Oisha-OS: Guruhning barcha a'zolarini ommaviy saqlash rejimini tasdiqladim!")
        if lead_scraper:
            asyncio.create_task(lead_scraper.sync_all_group_members(client=client, group_id=group_id))
        return True
    return False


async def _handle_business_scorecard(event: Any, text: str, msg_controller: Any, *, is_owner: bool) -> bool:
    if text not in ("/biznes_15", "/scorecard"):
        return False
    if not is_owner:
        return False
    await event.respond("⏳ Biznes metrikalar va Moliyaviy Chek-up hisoblanmoqda...")
    try:
        from src.schedulers.business_scorecard_scheduler import shared_amocrm_client
        from src.services.core.finance.business_scorecard import fetch_and_build_scorecard
        from src.services.core.finance.business_scorecard_format import format_scorecard_html

        amocrm = getattr(getattr(msg_controller, "crm", None), "amocrm", None)
        card = await fetch_and_build_scorecard(amocrm=amocrm or shared_amocrm_client())
        await event.respond(format_scorecard_html(card), parse_mode="html")
    except Exception as exc:
        logger.error("[ADMIN_CMD] /biznes_15 error: %s", exc, exc_info=True)
        await event.respond(f"❌ Biznes metrikalar hisobotida xatolik: {exc}")
    return True


async def _handle_reports(event: Any, text: str, msg_controller: Any, get_surgical_integration: Any) -> bool:
    if text == "/efficiency" and msg_controller:
        from src.services.core.airtable_sync import AirtableSync
        msg_controller.enterprise_reporter.airtable = AirtableSync()
        report = await msg_controller.enterprise_reporter.get_team_efficiency_report()
        await event.respond(report, parse_mode="markdown")
        return True

    if text in ("/report", "/stats"):
        await event.respond("⏳ Oisha-OS: Ma'lumot tayyorlanmoqda...")
        try:
            from src.services.core.crm.crm_daily_report import CRMDailyReporter
            amo = getattr(msg_controller.crm, "amocrm", None) if (msg_controller and getattr(msg_controller, "crm", None)) else get_surgical_integration().amocrm
            reporter = CRMDailyReporter(amocrm=amo)
            stats = await reporter.fetch_stats()
            if text == "/report":
                report_text = reporter.format_report(stats, reporter._load_prev_stats())
            else:
                report_text = f"📊 **Bugungi holat ({stats.date_label})**\nTushgan: {stats.total_leads} | {stats.new_lead_breakdown()} | Won: {stats.won} | Yutilgan bitimlar qiymati: {stats.budget_text(stats.revenue)}"
            await event.respond(report_text)
        except Exception as e:
            logger.error("[ADMIN_CMD] Report error: %s", e)
            await event.respond(f"❌ Xatolik: {e}")
        return True
    return False


async def _handle_audit_and_extra(event: Any, text: str, audit_agent: Any, auto_lead_agent: Any, meeting_scheduler: Any) -> bool:
    if text == "/audit" and audit_agent:
        await event.respond("👸 Oisha-OS: Oxirgi harakatlaringiz tahlil qilinmoqda...")
        report = await audit_agent.generate_audit_report(limit=100)
        await event.respond(report)
        return True
    if text == "/audit_leads" and auto_lead_agent:
        await event.respond("👸 Oisha-OS: Barcha yangi lidlar tahlil qilinmoqda...")
        report = await auto_lead_agent.audit_and_report_all()
        await event.respond(report)
        return True
    if text == "/meetings" and meeting_scheduler:
        report = await meeting_scheduler.get_upcoming_meetings_report()
        await event.respond(report)
        return True
    return False


async def _handle_client_qa(event: Any, text: str, client: Any, msg_controller: Any, get_surgical_integration: Any) -> bool:
    if not text.startswith("/mijoz"):
        return False
    query = text[len("/mijoz"):].strip()
    if not query:
        await event.respond(
            "ℹ️ **Foydalanish:** `/mijoz <ism yoki telefon> | <savol>`\n"
            "Masalan: `/mijoz Aziz Karimov | oxirgi qo'ng'iroqda nima kelishildi?`"
        )
        return True

    if "|" in query:
        client_ref, question = (p.strip() for p in query.split("|", 1))
    else:
        parts = query.split(" ", 1)
        client_ref, question = (parts[0], parts[1] if len(parts) > 1 else "Bu mijoz haqida umumiy holatni ayting.")

    if not client_ref or not question:
        await event.respond("❌ Iltimos, mijoz nomi/telefoni VA savolni kiriting: `/mijoz <mijoz> | <savol>`")
        return True

    await event.respond("🧠 Oisha barcha manbalardan (AmoCRM, Telegram, Airtable, Instagram) ma'lumot yig'moqda...")
    try:
        amocrm = getattr(msg_controller.crm, "amocrm", None) if (msg_controller and getattr(msg_controller, "crm", None)) else get_surgical_integration().amocrm
        from src.services.core.brain.client_qa import ClientQAError, answer_client_question

        lead_id = int(client_ref) if client_ref.isdigit() else None
        answer = await answer_client_question(
            question,
            amocrm=amocrm,
            db=getattr(msg_controller, "db", None),
            tg_client=client,
            lead_id=lead_id,
            name="" if lead_id else client_ref,
            phone=client_ref if client_ref.replace("+", "").isdigit() else "",
        )
        await event.respond(answer)
    except ClientQAError as exc:
        await event.respond(f"⚠️ {exc}")
    except Exception as exc:
        logger.error("[ADMIN_CMD] /mijoz error: %s", exc, exc_info=True)
        await event.respond(f"❌ Xatolik: {exc}")
    return True


async def _handle_promises(event: Any, text: str, msg_controller: Any, get_surgical_integration: Any) -> bool:
    if not (text == "/vadalar" or text.startswith("/vadalar ")):
        return False
    arg = text[len("/vadalar"):].strip()
    days = int(arg) if arg.isdigit() and 1 <= int(arg) <= 90 else 14
    await event.respond("⏳ To'lov va'dalari amoCRM izohlaridan yig'ilmoqda...")
    try:
        from src.services.evidence import build_promise_report
        from src.services.evidence.amocrm_notes import SOURCE, fetch_recent_notes
        from src.services.evidence.report_text import format_promise_report

        amocrm = getattr(msg_controller.crm, "amocrm", None) if (msg_controller and getattr(msg_controller, "crm", None)) else get_surgical_integration().amocrm
        messages, status = await fetch_recent_notes(amocrm, days=days)
        report = build_promise_report(messages, source_status={SOURCE: status})
        await event.respond(format_promise_report(report, days))
    except Exception as exc:
        logger.error("[ADMIN_CMD] /vadalar error: %s", exc, exc_info=True)
        await event.respond(f"❌ Xatolik: {exc}")
    return True


async def process_admin_commands(
    event,
    *,
    client: Any,
    bot_client: Any,
    msg_controller: Any,
    settings: Any,
    meeting_scheduler: Any,
    get_surgical_integration: Any,
    _negotiation_int: Any,
    lead_scraper: Any,
    audit_agent: Any,
    auto_lead_agent: Any,
    admin_bot: Any,
    TN5_GROUP_ID: Any,
    TN5_TOPIC_ID: Any,
) -> bool:
    """Admin commands processor."""
    if not (event.is_private and event.message.text and event.message.text.startswith("/")):
        return False

    from src import config

    sender_id = getattr(event, "sender_id", None)
    owner_id = getattr(config, "OWNER_ID", None)
    whitelist_ids = getattr(config, "WHITELIST_IDS", None) or []
    is_authorized = sender_id is not None and (
        sender_id == owner_id or sender_id in whitelist_ids
    )
    if not is_authorized:
        logger.warning(
            "[ADMIN_CMD] Ruxsatsiz foydalanuvchi admin buyruq yubordi: sender_id=%s text=%r",
            sender_id,
            event.message.text[:64],
        )
        return False

    text = event.message.text.strip()
    if text.startswith(("/calendar_email", "/calendar_invite")):
        from src.services.core.meetings.invite_workflow import handle_owner_command

        return await handle_owner_command(event, client, getattr(meeting_scheduler, "invites", None), int(owner_id or 0))
    if await _handle_voice_commands(event, text):
        return True
    if await _handle_sync_and_scraper(event, text, client, lead_scraper, TN5_GROUP_ID, TN5_TOPIC_ID):
        return True
    if await _handle_business_scorecard(event, text, msg_controller, is_owner=(owner_id is not None and sender_id == owner_id)):
        return True
    if await _handle_reports(event, text, msg_controller, get_surgical_integration):
        return True
    if await _handle_audit_and_extra(event, text, audit_agent, auto_lead_agent, meeting_scheduler):
        return True
    if await _handle_client_qa(event, text, client, msg_controller, get_surgical_integration):
        return True
    if await _handle_promises(event, text, msg_controller, get_surgical_integration):
        return True
    return False
