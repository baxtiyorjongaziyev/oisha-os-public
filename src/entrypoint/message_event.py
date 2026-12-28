"""
Telegram message event handler, self commands, and negotiation parser.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from src.context import app_ctx
from src.entrypoint.crm_push import run_autonomous_advice
from src.entrypoint.filters import (
    _is_personal_folder_sender,
    _should_block_private_userbot_reply,
)
from src.entrypoint.message_side_effects import (
    _PHONE_TASKS,
    _broadcast_incoming_message,
    _capture_sales_reminders,
    _handle_media_and_voice,
    _record_chat_manager,
    _sync_and_log_crm_channels,
)
from src.settings import settings

logger = logging.getLogger("OishaMsgEvent")


async def handle_new_message(event):
    """Barcha kiruvchi xabarlarni xavfsizlik va aqllilik bilan tahlil qilish."""
    from src.entrypoint.crm_push import sync_single_lead
    from src.handlers.message_handler import (
        advance_checkpoint,
        process_admin_commands,
        process_ai_reply,
        process_elite_intake,
        process_hisobchi,
    )

    client = getattr(app_ctx, "client", None)
    bot_client = getattr(app_ctx, "bot_client", None)
    safe_responder = getattr(app_ctx, "safe_responder", None)
    if safe_responder is None:
        from src.services.core.safe_responder import SafeResponder
        safe_responder = SafeResponder()
        app_ctx.safe_responder = safe_responder
    voice_processor = getattr(app_ctx, "voice_processor", None)
    auto_lead_agent = getattr(app_ctx, "auto_lead_agent", None)
    folder_manager = getattr(app_ctx, "folder_manager", None)
    admin_bot = getattr(app_ctx, "admin_bot", None)
    auto_reply_gate = getattr(app_ctx, "auto_reply_gate", None)
    if auto_reply_gate is None:
        from src.services.core import auto_reply_gate
    surgical_integration = getattr(app_ctx, "surgical_integration", None)
    action_parser = getattr(app_ctx, "action_parser", None)

    tn5_group_id = getattr(settings, "TN5_GROUP_ID", None)
    tn5_topic_id = getattr(settings, "TN5_TOPIC_ID", None)

    if client and safe_responder:
        me = await client.get_me()
        await safe_responder.update_me_id(me.id)
        if event.is_private and not event.out and event.sender_id:
            from src.services.core.attendance import owner_notice
            from src.time_utils import get_local_now

            if owner_notice.is_absence(event.message.message or ""):
                from src.database_pool import db_pool

                result = await owner_notice.capture_userbot(
                    db_pool, event, owner_id=int(settings.OWNER_ID or 0),
                    account_id=int(me.id), now=get_local_now(),
                )
                if result is not None:
                    # Employee attendance is not a customer message.
                    if result == "recorded":
                        await advance_checkpoint(event, app_ctx.msg_controller)
                    return

    sender, sender_name, msg_text = await _broadcast_incoming_message(event)
    await _record_chat_manager(event, sender, sender_name)
    await advance_checkpoint(event, app_ctx.msg_controller)

    if tn5_group_id and event.chat_id == tn5_group_id and getattr(event.message.reply_to, "reply_to_msg_id", None) == tn5_topic_id:
        asyncio.create_task(sync_single_lead(event))
        return

    if await process_admin_commands(
        event,
        client=client,
        bot_client=bot_client,
        msg_controller=app_ctx.msg_controller,
        settings=settings,
        meeting_scheduler=getattr(app_ctx, "meeting_scheduler", None),
        get_surgical_integration=getattr(app_ctx, "get_surgical_integration", None),
        _negotiation_int=_negotiation_int,
        lead_scraper=getattr(app_ctx, "lead_scraper", None),
        audit_agent=getattr(app_ctx, "audit_agent", None),
        auto_lead_agent=auto_lead_agent,
        admin_bot=admin_bot,
        TN5_GROUP_ID=tn5_group_id,
        TN5_TOPIC_ID=tn5_topic_id,
    ):
        return

    message_text = event.message.message or ""
    chat_id = event.chat_id
    if await process_hisobchi(
        event,
        client=client,
        sender=sender,
        message_text=message_text,
        msg_controller=app_ctx.msg_controller,
        voice_processor=voice_processor,
        settings=settings,
    ):
        return

    await _sync_and_log_crm_channels(event, sender, sender_name, message_text, chat_id)

    personal = await _is_personal_folder_sender(sender)
    is_private_human_dm = event.is_private and not event.out and not getattr(sender, "bot", False)
    if not personal and is_private_human_dm:
        # process_elite_intake yangi kontaktni CRMʼga sinxronlab, shu joyning
        # oʻzida is_crm_syncedʼni true qilib qoʻyishi mumkin — shuning uchun
        # holatni intake chaqirilishidan OLDIN oʻqib olamiz, aks holda yangi
        # lead oʻsha birinchi xabarning oʻzida "mavjud kontakt" deb ham
        # hisoblanib, ikkinchi (keraksiz) signal hosil boʻladi.
        was_already_synced = await app_ctx.msg_controller.db.is_crm_synced(event.sender_id)

        await process_elite_intake(
            event,
            sender=sender,
            message_text=message_text,
            sender_name=sender_name,
            msg_controller=app_ctx.msg_controller,
            auto_lead_agent=auto_lead_agent,
            folder_manager=folder_manager,
            admin_bot=admin_bot,
            bot_client=bot_client,
            welcome_manager=app_ctx.welcome_manager,
            TN5_GROUP_ID=tn5_group_id,
        )
        if was_already_synced:
            from src.handlers.msg_pipeline.existing_contact_signal import (
                process_existing_contact_signal,
            )
            asyncio.create_task(
                process_existing_contact_signal(
                    event,
                    sender=sender,
                    message_text=message_text,
                    sender_name=sender_name,
                    msg_controller=app_ctx.msg_controller,
                    bot_runtime=getattr(app_ctx, "bot_runtime", None),
                )
            )
        from src.services.core.crm.phone_hunter.dm_hook import (
            has_potential_phone_signal,
            process_dm_phone_event,
        )
        if has_potential_phone_signal(message_text, event.message):
            phone_task = asyncio.create_task(
                process_dm_phone_event(
                    event,
                    sender=sender,
                    sender_name=sender_name,
                    message_text=message_text,
                    msg_controller=app_ctx.msg_controller,
                    client=client,
                )
            )
            _PHONE_TASKS.add(phone_task)
            phone_task.add_done_callback(_PHONE_TASKS.discard)

    await _capture_sales_reminders(event, sender, sender_name, message_text, tasks=_PHONE_TASKS)
    await _handle_media_and_voice(event, sender, sender_name)
    if not _should_block_private_userbot_reply(event):
        if safe_responder is None or await safe_responder.should_respond(event):
            await process_ai_reply(
                event,
                client=client,
                sender=sender,
                chat_id=chat_id,
                sender_name=sender_name,
                message_text=message_text,
                msg_controller=app_ctx.msg_controller,
                auto_reply_gate=auto_reply_gate,
                safe_responder=safe_responder,
                scouter=app_ctx.scouter,
                surgical_integration=surgical_integration,
                action_parser=action_parser,
                admin_bot=admin_bot,
            )


def _negotiation_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


async def handle_message_edited(event: Any) -> None:
    """Mijoz/xodim xabarni tahrirlasa — audit uchun log + owner ogohlantirish.

    Narx yoki shartnoma tafsiloti keyinchalik "tuzatilsa", asl matn logda
    qolishi kerak — Telethon buni faqat ``MessageEdited`` orqali beradi,
    ``NewMessage`` uni umuman koʻrmaydi.
    """
    if event.is_private and event.out:
        return
    try:
        sender = await event.get_sender()
        sender_name = getattr(sender, "first_name", None) or getattr(sender, "title", "Nomaʼlum")
        new_text = (event.message.message or "")[:2000]
        logger.info(
            "[MESSAGE EDITED] chat=%s sender=%s msg_id=%s new_text=%r",
            event.chat_id, sender_name, event.id, new_text,
        )
        if app_ctx.msg_controller and getattr(sender, "id", None):
            await app_ctx.msg_controller.db.log_message(
                sender.id, f"[TAHRIRLANGAN] {new_text}", is_ai=False,
            )
    except Exception as exc:
        logger.error("[MESSAGE EDITED] handler failed: %s", exc, exc_info=True)


async def handle_message_deleted(event: Any) -> None:
    """Xabar oʻchirilganda log qoldiradi (Telethon oʻchirilgan matnni bermaydi,
    faqat msg_idʼlarni — shuning uchun faqat voqeani qayd etamiz)."""
    try:
        logger.info(
            "[MESSAGE DELETED] chat=%s deleted_ids=%s",
            getattr(event, "chat_id", None), list(event.deleted_ids),
        )
    except Exception as exc:
        logger.error("[MESSAGE DELETED] handler failed: %s", exc, exc_info=True)


async def self_command_handler(event):
    """Handle commands from the owner in 'Saved Messages'."""
    if not event.message.text:
        return
    from src.handlers.msg_pipeline.admin_commands import process_admin_commands

    await process_admin_commands(
        event,
        client=getattr(app_ctx, "client", None),
        bot_client=getattr(app_ctx, "bot_client", None),
        msg_controller=getattr(app_ctx, "msg_controller", None),
        settings=settings,
        meeting_scheduler=getattr(app_ctx, "meeting_scheduler", None),
        get_surgical_integration=getattr(app_ctx, "get_surgical_integration", None),
        _negotiation_int=getattr(app_ctx, "_negotiation_int", None),
        lead_scraper=getattr(app_ctx, "lead_scraper", None),
        audit_agent=getattr(app_ctx, "audit_agent", None),
        auto_lead_agent=getattr(app_ctx, "auto_lead_agent", None),
        admin_bot=getattr(app_ctx, "admin_bot", None),
        TN5_GROUP_ID=getattr(settings, "TN5_GROUP_ID", None),
        TN5_TOPIC_ID=getattr(settings, "TN5_TOPIC_ID", None),
    )


__all__ = [
    "_PHONE_TASKS",
    "_broadcast_incoming_message",
    "_capture_sales_reminders",
    "_handle_media_and_voice",
    "_negotiation_int",
    "_record_chat_manager",
    "_sync_and_log_crm_channels",
    "handle_message_deleted",
    "handle_message_edited",
    "handle_new_message",
    "run_autonomous_advice",
    "self_command_handler",
]
