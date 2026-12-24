"""Menejer javobi: "bu kirimni kim yopgan?" savoliga reply -> Airtable "Sotuvchi" ustuni.

Oisha kirim sotuvchisini topa olmasa, Sotuv guruhida menejerlarning oʻzidan soʻraydi
(income_supervisor). Shu savolga javob qilingan xabar bu yerda oʻqiladi: javobda
bitta sotuvchi aniq koʻrinsa (ism, @username yoki "men"), u Airtableʼga yoziladi.
Aniq boʻlmasa — hech narsa yozilmaydi, qayta soʻraladi (taxmin qilinmaydi).
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any, Callable, Dict, Optional

from src.private_identity import real_text
from src.services.core.finance import income_supervisor as sup
from src.services.core.finance import team_directory

logger = logging.getLogger("OishaIncomeSellerReply")

_SELF_WORDS = {"men", "meniki", "oʻzim", "ozim", "мен"}
_APOSTROPHES = str.maketrans({"\u0027": "ʻ", "\u2018": "ʻ", "\u2019": "ʻ", "\u02bc": "ʻ"})
_WORD_RE = re.compile(r"@?[\wʻʼ‘’'-]+", re.UNICODE)


def _norm_handle(value: str) -> str:
    return (value or "").strip().lstrip("@").lower()


def resolve_answer(text: str, sender_username: Optional[str], team: Dict[str, Dict[str, str]]) -> Optional[str]:
    """Javob matnidan bitta sotuvchi (Jamoa rec_id). Bir nechta yoki hech biri boʻlsa — None."""
    eligible = team_directory.eligible(team)
    by_handle = {_norm_handle(team[rid]["handle"]): rid for rid in eligible if team[rid].get("handle")}
    found = set()
    words = _WORD_RE.findall(text or "")
    for word in words:
        if word.startswith("@"):
            rid = by_handle.get(_norm_handle(word))
            if rid:
                found.add(rid)
            continue
        if len(word) >= team_directory.MIN_KEY:
            rid = team_directory.find_seller(team, word)
            if rid:
                found.add(rid)
    if not found and any(w.lower().translate(_APOSTROPHES) in _SELF_WORDS for w in words):
        rid = by_handle.get(_norm_handle(sender_username or ""))
        if rid:
            found.add(rid)
    return next(iter(found)) if len(found) == 1 else None


def is_team_member(username: Optional[str], team: Dict[str, Dict[str, str]]) -> bool:
    handle = _norm_handle(username or "")
    return bool(handle) and any(_norm_handle(i.get("handle", "")) == handle for i in team.values())


def _text(message: Any) -> str:
    return (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()


def _target(message: Any) -> Optional[str]:
    reply = getattr(message, "reply_to_message", None)
    chat = getattr(message, "chat", None)
    if reply is None or chat is None:
        return None
    return sup.pending_record_for(int(getattr(chat, "id", 0) or 0), int(getattr(reply, "message_id", 0) or 0))


async def handle_answer(message: Any, *, is_admin: Callable[[int], bool], airtable_sync: Any = None) -> str:
    """Javobni qayta ishlaydi; natija kodi testlar uchun qaytariladi."""
    rec_id = _target(message)
    user = getattr(message, "from_user", None)
    if not rec_id or user is None or getattr(user, "is_bot", False):
        return "ignored"
    try:
        team = await team_directory.load_team()
    except team_directory.TeamDirectoryError:
        await message.reply("⚠️ Airtable dagi Jamoa jadvalini oʻqiy olmadim, javobni hozir yozib boʻlmaydi.",
                            parse_mode=None)
        return "team_error"
    username = getattr(user, "username", None)
    if not (is_team_member(username, team) or is_admin(int(getattr(user, "id", 0) or 0))):
        return "not_team"
    seller_id = resolve_answer(_text(message), username, team)
    if not seller_id:
        await message.reply(
            real_text("Kim yopganini aniq tushunmadim. Shu savolga javob qilib bitta sotuvchi ismini yozing "
            "(masalan: Sigmona) yoki oʻzingiz boʻlsangiz \"men\" deb yozing."),
            parse_mode=None,
        )
        return "unclear"
    if not await sup.record_seller_answer(rec_id, seller_id, airtable_sync):
        await message.reply("⚠️ Javobni Airtableʼga yozib boʻlmadi. Birozdan keyin shu savolga qayta javob qiling.",
                            parse_mode=None)
        return "write_failed"
    who = html.escape(getattr(user, "first_name", None) or username or "menejer")
    await message.reply(
        f"✅ Yozib qoʻydim: bu kirim sotuvchisi — {team_directory.seller_label(team, seller_id)}.\n"
        f"Manba: {who} javobi.",
        parse_mode="HTML",
    )
    return "recorded"


def register_income_seller_reply_handlers(dispatcher: Any, *, is_admin: Callable[[int], bool]) -> None:
    """Hamroh va boshqa guruh handlerlaridan OLDIN ulanadi."""
    msg_router = getattr(dispatcher, "message", None)
    if msg_router is None:
        return

    async def _matches(message: Any) -> bool:
        try:
            return _target(message) is not None and bool(_text(message))
        except Exception:
            logger.debug("[INCOME-REPLY] filter skipped", exc_info=True)
            return False

    async def _handle(message: Any) -> None:
        try:
            await handle_answer(message, is_admin=is_admin)
        except Exception:
            logger.error("[INCOME-REPLY] Javobni qayta ishlashda xato.", exc_info=True)

    msg_router.register(_handle, _matches)
    logger.info("[INCOME-REPLY] Kirim sotuvchisi javobi handleri faol.")
