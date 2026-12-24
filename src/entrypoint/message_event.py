"""
Telegram message event handler, self commands, and negotiation parser.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any

from src.settings import settings
from src.context import app_ctx
from src.entrypoint.filters import (
    _should_block_private_userbot_reply,
    _is_personal_folder_sender,
)
from src.entrypoint.crm_push import (
    run_autonomous_advice,
)

logger = logging.getLogger("OishaMsgEvent")
_PHONE_TASKS: set = set()


async def _broadcast_incoming_message(event: Any) -> tuple[Any, str, str]:
    from src.api.live_monitor import broadcast_event
    sender = await event.get_sender()
    sender_name = getattr(sender, "first_name", "User")
    msg_text = (event.message.message or "")[:200]
    chat_title = getattr(event.chat, "title", None) or sender_name
    await broadcast_event({
        "type": "message", "chat_id": event.chat_id, "chat_name": chat_title,
        "sender": sender_name, "text": msg_text, "is_private": event.is_private, "message_id": event.id,
    })
    return sender, sender_name, msg_text


async def _record_chat_manager(event: Any, sender: Any, sender_name: str) -> None:
    """Shaxsiy suhbatni AI Chat Manager dialoglariga yozadi (panel /api/chat/)."""
    text = event.message.message or ""
    if not (event.is_private and not event.out and text.strip()) or getattr(sender, "bot", False):
        return
    try:
        from src.services.core.chat_manager import store
        name = " ".join(
            p for p in (getattr(sender, "first_name", ""), getattr(sender, "last_name", "")) if p
        )
        await asyncio.to_thread(
            store.record_message, "telegram", str(event.chat_id), text,
            name=name, phone=getattr(sender, "phone", "") or "",
        )
    except Exception as exc:  # noqa: BLE001 - panel logging must never break replies
        logger.warning(f"[CHAT-MANAGER] record failed: {exc}")


async def _sync_and_log_crm_channels(event: Any, sender: Any, sender_name: str, message_text: str, chat_id: int) -> None:
    if not (event.is_private and not event.out and message_text):
        return
    try:
        if app_ctx.msg_controller:
            await app_ctx.msg_controller.db.log_message(sender.id, message_text, is_ai=False)
        if 'src.main' in sys.modules and hasattr(sys.modules['src.main'], 'session_manager'):
            sys.modules['src.main'].session_manager.add_message(sender.id, sender_name, message_text, getattr(sender, 'phone', None))

        crm_client = getattr(getattr(app_ctx.msg_controller, "crm", None), "amocrm", None) if app_ctx.msg_controller else None
        db_instance = getattr(app_ctx.msg_controller, "db", None) if app_ctx.msg_controller else None
        from src.services.core.crm.non_client_filter import is_sender_marked_as_non_client
        is_nc, nc_reason = await is_sender_marked_as_non_client(
            crm_client,
            phone=getattr(sender, "phone", None),
            user_id=getattr(sender, "id", None),
            name=sender_name,
            db=db_instance,
            username=getattr(sender, "username", None),
        )
        if is_nc:
            logger.info(f"[AMOCRM CHAT FILTER] Sender {sender_name} is 'mijoz emas' ({nc_reason}). Skipping CRM chat sync.")
            return

        chat_secret = getattr(settings, 'AMOCRM_CHAT_CHANNEL_SECRET', None)
        if hasattr(chat_secret, "get_secret_value"):
            chat_secret = chat_secret.get_secret_value()
        chat_secret = str(chat_secret or "")

        from src.services.core.crm.tg_amo_bridge.config import bridge_enabled

        # When the bridge is on it syncs this message itself; skip the legacy path (duplicates).
        if chat_secret and not bridge_enabled():
            from src.services.core.crm.amocrm_chat import AmoCRMChatClient
            chat_client = AmoCRMChatClient(
                amocrm_account_id=settings.AMOCRM_CHAT_ACCOUNT_ID,
                channel_id=settings.AMOCRM_CHAT_CHANNEL_ID,
                channel_secret=chat_secret,
            )
            asyncio.create_task(chat_client.send_message_to_amocrm(
                user_id=sender.id, chat_id=chat_id, text=message_text,
                sender_name=sender_name, phone=getattr(sender, 'phone', None),
            ))
        asyncio.create_task(run_autonomous_advice(chat_id, sender_name, message_text))
    except Exception as log_ex:
        logger.error(f"[USERBOT] Failed to log incoming message: {log_ex}")


async def _handle_media_and_voice(event: Any, sender: Any, sender_name: str) -> None:
    client = getattr(app_ctx, "client", None)
    voice_processor = getattr(app_ctx, "voice_processor", None)
    admin_bot = getattr(app_ctx, "admin_bot", None)
    surgical_integration = getattr(app_ctx, "surgical_integration", None)
    auto_reply_gate = getattr(app_ctx, "auto_reply_gate", None)
    if auto_reply_gate is None:
        from src.services.core import auto_reply_gate

    msg = event.message
    is_audio = bool(msg.voice or msg.video_note or msg.audio)
    if event.is_private and not event.out and is_audio and voice_processor:
        from src.handlers.message_handler import process_voice
        await process_voice(
            event, client=client, sender=sender, sender_name=sender_name,
            msg_controller=app_ctx.msg_controller, voice_processor=voice_processor,
            admin_bot=admin_bot, surgical_integration=surgical_integration,
            auto_reply_gate=auto_reply_gate,
        )
    if event.is_private and not event.out and not is_audio and (msg.photo or msg.document):
        from src.handlers.message_handler import process_media
        await process_media(
            event, client=client, sender_name=sender_name,
            msg_controller=app_ctx.msg_controller, admin_bot=admin_bot,
            voice_processor=voice_processor,
        )


async def handle_new_message(event):
    """Barcha kiruvchi xabarlarni xavfsizlik va aqllilik bilan tahlil qilish."""
    from src.handlers.message_handler import (
        advance_checkpoint,
        process_admin_commands,
        process_hisobchi,
        process_elite_intake,
        process_ai_reply,
    )
    from src.entrypoint.crm_push import sync_single_lead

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
        # process_elite_intake yangi kontaktni CRM'ga sinxronlab, shu joyning
        # o'zida is_crm_synced'ni true qilib qo'yishi mumkin — shuning uchun
        # holatni intake chaqirilishidan OLDIN o'qib olamiz, aks holda yangi
        # lead o'sha birinchi xabarning o'zida "mavjud kontakt" deb ham
        # hisoblanib, ikkinchi (keraksiz) signal hosil bo'ladi.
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

    await _capture_sales_reminders(event, sender, sender_name, message_text)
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


async def _capture_sales_reminders(event: Any, sender: Any, sender_name: str, message_text: str) -> None:
    """Guruhda Oishaga (reply/mention) yozilgan xabardan eslatmalarni fon rejimida ajratadi."""
    try:
        if event.is_private or event.out or getattr(sender, "bot", False) or not (message_text or "").strip():
            return
        me = await event.client.get_me()
        username = (getattr(me, "username", "") or "").lower()
        mentioned = bool(username and f"@{username}" in message_text.lower())
        reply_msg = await event.get_reply_message() if event.message.reply_to else None
        replied_to_us = False
        if reply_msg is not None:
            reply_sender = await reply_msg.get_sender()
            replied_to_us = bool(reply_msg.out or getattr(reply_sender, "bot", False))
        if not (mentioned or replied_to_us):
            return
        reply_to = event.message.reply_to
        thread_id = None
        if reply_to is not None and getattr(reply_to, "forum_topic", False):
            thread_id = getattr(reply_to, "reply_to_top_id", None) or getattr(reply_to, "reply_to_msg_id", None)
        replied_text = (getattr(reply_msg, "raw_text", "") or "") if reply_msg is not None else ""

        from src.services.core.sales_reminders import capture_from_message

        task = asyncio.create_task(capture_from_message(
            chat_id=event.chat_id,
            thread_id=thread_id,
            message_id=event.message.id,
            user_id=event.sender_id,
            user_name=sender_name,
            text=message_text,
            replied_text=replied_text,
        ))
        _PHONE_TASKS.add(task)
        task.add_done_callback(_PHONE_TASKS.discard)
    except Exception:
        logger.debug("sales_reminder_capture_skipped", exc_info=True)


def _negotiation_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


async def handle_message_edited(event: Any) -> None:
    """Mijoz/xodim xabarni tahrirlasa — audit uchun log + owner ogohlantirish.

    Narx yoki shartnoma tafsiloti keyinchalik "tuzatilsa", asl matn logda
    qolishi kerak — Telethon buni faqat ``MessageEdited`` orqali beradi,
    ``NewMessage`` uni umuman ko'rmaydi.
    """
    if event.is_private and event.out:
        return
    try:
        sender = await event.get_sender()
        sender_name = getattr(sender, "first_name", None) or getattr(sender, "title", "Noma'lum")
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
    """Xabar o'chirilganda log qoldiradi (Telethon o'chirilgan matnni bermaydi,
    faqat msg_id'larni — shuning uchun faqat voqeani qayd etamiz)."""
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
