"""Telegram message event side effects: live broadcast, panel logging, CRM sync, media, reminders."""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from src.context import app_ctx
from src.entrypoint.crm_push import run_autonomous_advice
from src.settings import settings

logger = logging.getLogger("OishaMsgEvent")
_PHONE_TASKS: set = set()
_BACKGROUND_TASKS: set = set()


def _spawn_background_task(coro: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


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


async def _sync_and_log_crm_channels(
    event: Any, sender: Any, sender_name: str, message_text: str, chat_id: int
) -> None:
    if not (event.is_private and not event.out and message_text):
        return
    try:
        if app_ctx.msg_controller:
            await app_ctx.msg_controller.db.log_message(sender.id, message_text, is_ai=False)
        if "src.main" in sys.modules and hasattr(sys.modules["src.main"], "session_manager"):
            sys.modules["src.main"].session_manager.add_message(
                sender.id, sender_name, message_text, getattr(sender, "phone", None)
            )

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

        chat_secret = getattr(settings, "AMOCRM_CHAT_CHANNEL_SECRET", None)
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
            _spawn_background_task(chat_client.send_message_to_amocrm(
                user_id=sender.id, chat_id=chat_id, text=message_text,
                sender_name=sender_name, phone=getattr(sender, "phone", None),
            ))
        _spawn_background_task(run_autonomous_advice(chat_id, sender_name, message_text))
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


async def _capture_sales_reminders(
    event: Any, sender: Any, sender_name: str, message_text: str,
    tasks: set | None = None,
) -> None:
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

        bucket = _PHONE_TASKS if tasks is None else tasks
        task = asyncio.create_task(capture_from_message(
            chat_id=event.chat_id,
            thread_id=thread_id,
            message_id=event.message.id,
            user_id=event.sender_id,
            user_name=sender_name,
            text=message_text,
            replied_text=replied_text,
        ))
        bucket.add(task)
        task.add_done_callback(bucket.discard)
    except Exception:
        logger.debug("sales_reminder_capture_skipped", exc_info=True)
