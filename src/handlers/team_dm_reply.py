"""Jamoa aʼzosi @jonairobot ga shaxsan yozsa — Oisha AI javob beradi.

Faqat shaxsiy chat, faqat jamoa roʻyxatidagi aʼzo (admin emas: adminlar oʻz
buyruq/qidiruv handlerlariga ega). Boshqa hamma xabar keyingi handlerlarga oʻtadi.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable

logger = logging.getLogger(__name__)


def _text_of(message: Any) -> str:
    return getattr(message, "text", None) or getattr(message, "caption", None) or ""


def build_team_dm_filter(is_admin: Callable[[int], bool]) -> Callable[[Any], Any]:
    async def _is_team_dm(message: Any) -> bool:
        try:
            chat = getattr(message, "chat", None)
            user = getattr(message, "from_user", None)
            if getattr(chat, "type", None) != "private" or user is None or getattr(user, "is_bot", False):
                return False
            text = _text_of(message).strip()
            if not text or text.startswith("/"):
                return False
            if is_admin(user.id):
                return False
            from src.services.core.daily_priority.team import find_member

            return find_member(user.id) is not None
        except Exception:
            logger.error("[TEAM-DM] Filtrda xato.", exc_info=True)
            return False

    return _is_team_dm


def _owner_text(message: Any, owner_id: int) -> bool:
    user = getattr(message, "from_user", None)
    chat = getattr(message, "chat", None)
    if not owner_id or not user or user.is_bot or user.id != owner_id:
        return False
    if not chat or chat.type != "private" or chat.id != owner_id:
        return False
    text = (getattr(message, "text", None) or "").strip()
    if not text or text.startswith("/"):
        return False
    from src.services.core.reminder_requests import looks_like_request

    return looks_like_request(text) or not re.search(r"\d{2}\)?\s?\d{3}\s?\d{2}\s?\d{2}", text)


async def _owner_reply(message: Any) -> None:
    from src.services.core import reminder_requests
    from src.services.core.jamoa_ritm.astra import generate_answer
    from src.utils.telegram_text import answer_formatted

    text = message.text.strip()
    req = reminder_requests.request_from_message(message, message.from_user.first_name or "Owner", text)
    answer = await reminder_requests.handle(req)
    if answer is None and reminder_requests.looks_like_request(text):
        answer = "Eslatma xizmati hozir ishlamayapti."
    if answer is None:
        answer = await generate_answer(
            "Sen Oisha, Jon Branding yordamchisisan. Qisqa va tabiiy javob ber. "
            "Tashqi amallar bajarganingni yoki tizimlarni tekshirganingni daʼvo qilma.",
            text,
        )
    await answer_formatted(message, answer[:3900] if answer else "Hozir javob ololmadim. Qayta urinib koʻring.")


def register_team_dm_handlers(
    dispatcher: Any, *, msg_controller: Any, is_admin: Callable[[int], bool],
    owner_id: int = 0,
) -> None:
    if owner_id:
        dispatcher.message.register(_owner_reply, lambda message: _owner_text(message, owner_id))

    async def _handle_team_dm(message: Any) -> None:
        user = message.from_user
        text = _text_of(message).strip()
        try:
            from src.services.core import reminder_requests
            from src.utils.telegram_text import answer_formatted

            req = reminder_requests.request_from_message(message, user.first_name or "Jamoa", text)
            reminder_reply = await reminder_requests.handle(req)
            if reminder_reply:
                await answer_formatted(message, reminder_reply)
                return
            answer = await msg_controller.get_response(
                user_id=user.id,
                user_name=user.first_name or "Jamoa",
                message=text,
                context={
                    "username": user.username or "yoq",
                    "is_business": False,
                    "chat_id": message.chat.id,
                    "is_team_dm": True,
                    "is_bot": False,
                },
            )
            if answer:
                await answer_formatted(message, answer)
        except Exception:
            logger.error("[TEAM-DM] Javob berishda xato.", exc_info=True)

    dispatcher.message.register(_handle_team_dm, build_team_dm_filter(is_admin))
    logger.info("[TEAM-DM] Faol.")
