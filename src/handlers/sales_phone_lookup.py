"""Aiogram handler: seller writes a bare phone in the sales group -> Telegram contact card.

The seller types ``90 123 45 67`` (optionally with the client's name) in their
topic. Oisha resolves the number to a Telegram user and answers in the same
topic with a contact card, so one tap opens the chat. Found numbers are also
noted on the open amoCRM deal for that phone.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from src.handlers.group_lead_assign import allowed_sales_group_ids
from src.handlers.missing_phone_reply import _is_authorized_staff, _msg_text
from src.services.core.telegram.phone_lookup import (
    STATUS_FOUND,
    STATUS_LIMIT,
    STATUS_NOT_FOUND,
    LookupResult,
    PhoneLookupService,
)

logger = logging.getLogger("OishaSalesPhoneLookup")
_BACKGROUND_TASKS: set[asyncio.Task] = set()

# Whole message = optional name + one phone + optional name. Anything else
# (questions, reports, "998... kimning lidi") belongs to other handlers.
_PHONE_TOKEN_RE = re.compile(r"[+\d()\-]+")
_MAX_TEXT_LEN = 80
_STOP_WORDS = {
    "tel", "telefon", "raqam", "raqami", "mijoz", "ism",
    "username", "usernamesi", "telegram", "telegrami", "top", "topib", "ber", "bering",
}
_REJECT_WORDS = {"kimning", "lidi"}


def parse_bare_phone(text: str) -> tuple[str, str]:
    """Return ``(phone, name)`` when the message is only a phone (+ name)."""
    text = (text or "").strip()
    if not text or len(text) > _MAX_TEXT_LEN:
        return "", ""
    tokens = text.replace(",", " ").replace(":", " ").replace(";", " ").split()
    phone_idx = [i for i, t in enumerate(tokens) if _PHONE_TOKEN_RE.fullmatch(t) and any(c.isdigit() for c in t)]
    if not phone_idx or phone_idx != list(range(phone_idx[0], phone_idx[-1] + 1)):
        return "", ""
    phone = " ".join(tokens[i] for i in phone_idx)
    if not 9 <= sum(c.isdigit() for c in phone) <= 15:
        return "", ""
    words = [t.strip(".") for i, t in enumerate(tokens) if i not in set(phone_idx)]
    if any(w.lower() in _REJECT_WORDS or not w.isalpha() for w in words if w and w != "-"):
        return "", ""
    name_words = [w for w in words if w and w != "-" and w.lower() not in _STOP_WORDS]
    if len(name_words) > 3:
        return "", ""
    return phone, " ".join(name_words)


def _contact_names(result: LookupResult, typed_name: str) -> tuple[str, str]:
    if typed_name:
        return typed_name, ""
    user = result.user or {}
    first = (user.get("first_name") or "").strip()
    if first:
        return first, (user.get("last_name") or "").strip()
    return result.phone[-4:], ""


def _status_text(result: LookupResult) -> str:
    if result.status == STATUS_NOT_FOUND:
        return (
            f"❌ {result.phone} Telegramda topilmadi: raqamda Telegram yoʻq "
            "yoki egasi raqam orqali qidirishni yopgan."
        )
    if result.status == STATUS_LIMIT:
        return "⏳ Bugungi qidiruv limiti tugadi. Ertaga yana urinib koʻring."
    return "⚠️ Hozir qidirib boʻlmadi. Birozdan keyin qayta yozing."


def _username_text(result: LookupResult) -> str:
    """Second line of the answer: the confirmed username or the probable ones."""
    username = (result.user or {}).get("username")
    if username:
        return f"✅ {result.phone}\n@{username}"
    if result.candidates:
        handles = "\n".join(f"@{h}" for h in result.candidates)
        return (
            f"❓ {result.phone}\nTaxminiy, yozishmada shu raqam yonida turgan:\n{handles}\n"
            "Yozishdan oldin profilini tekshiring."
        )
    if result.status == STATUS_FOUND:
        return f"ℹ️ {result.phone}: Telegrami bor, username qoʻymagan."
    return _status_text(result)


async def _note_on_lead(get_amocrm_client: Callable[[], Any], result: LookupResult) -> None:
    amocrm = get_amocrm_client() if get_amocrm_client else None
    user = result.user or {}
    if amocrm is None or not user.get("user_id"):
        return
    try:
        lead = await asyncio.to_thread(amocrm.find_active_lead_by_phone, result.phone)
        if not lead or not lead.get("id"):
            return
        handle = f"@{user['username']}" if user.get("username") else f"ID {user['user_id']}"
        await asyncio.to_thread(
            amocrm.add_lead_note, int(lead["id"]), f"Telegram topildi: {handle} ({result.phone})"
        )
    except Exception:
        logger.debug("[SALES-PHONE-LOOKUP] amoCRM note skipped", exc_info=True)


async def answer_phone_lookup(
    message: Any,
    service: PhoneLookupService,
    *,
    get_amocrm_client: Callable[[], Any] | None = None,
) -> LookupResult:
    phone_raw, typed_name = parse_bare_phone(_msg_text(message))
    result = await service.lookup(phone_raw)
    bot = message.bot
    thread_id = getattr(message, "message_thread_id", None)
    chat_id = message.chat.id
    if result.status != STATUS_FOUND:
        await bot.send_message(
            chat_id, _username_text(result), message_thread_id=thread_id,
            reply_to_message_id=message.message_id,
        )
        return result
    first, last = _contact_names(result, typed_name)
    await bot.send_contact(
        chat_id, phone_number=result.phone, first_name=first, last_name=last or None,
        message_thread_id=thread_id, reply_to_message_id=message.message_id,
    )
    await bot.send_message(chat_id, _username_text(result), message_thread_id=thread_id)
    if not result.cached and get_amocrm_client is not None:
        task = asyncio.create_task(_note_on_lead(get_amocrm_client, result))
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
    return result


def register_sales_phone_lookup_handlers(
    dispatcher: Any,
    *,
    service: PhoneLookupService,
    is_admin: Callable[[int], bool],
    get_amocrm_client: Callable[[], Any] | None = None,
    group_ids_getter: Callable[[], set[int]] = allowed_sales_group_ids,
) -> None:
    msg_router = getattr(dispatcher, "message", None)
    if msg_router is None or not service.available:
        logger.info("[SALES-PHONE-LOOKUP] qidiruv manbasi yoʻq, handler ulanmadi.")
        return

    async def _matches(message: Any) -> bool:
        try:
            chat = getattr(message, "chat", None)
            if chat is None or getattr(message, "reply_to_message", None) is not None:
                return False
            if int(getattr(chat, "id", 0) or 0) not in group_ids_getter():
                return False
            if not _is_authorized_staff(getattr(message, "from_user", None), is_admin):
                return False
            return bool(parse_bare_phone(_msg_text(message))[0])
        except Exception:
            logger.debug("[SALES-PHONE-LOOKUP] filter skipped", exc_info=True)
            return False

    async def _handle(message: Any) -> None:
        try:
            await answer_phone_lookup(message, service, get_amocrm_client=get_amocrm_client)
        except Exception:
            logger.warning("[SALES-PHONE-LOOKUP] answer failed", exc_info=True)

    msg_router.register(_handle, _matches)
    logger.info(
        "[SALES-PHONE-LOOKUP] faol (skaut=%s, kunlik limit=%s).", service.uses_scout, service.daily_limit
    )
