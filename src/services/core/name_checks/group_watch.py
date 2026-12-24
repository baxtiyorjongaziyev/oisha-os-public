"""“Umumiy tekshiruv” guruhini kuzatish: rasmdagi nomni oldindan oʻqiydi, nom umuman boʻlmasa soʻraydi.

Soʻrov tushunarli boʻlsa, Oisha guruhga hech narsa yozmaydi (egasi, 2026-12-24: sotuvchidan
xabarni qayta yozish soʻralmasin). Savol faqat nom matnda ham, rasmda ham, ovozda ham boʻlmasa
beriladi, har soʻrovga bir marta.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List

from src.private_identity import real_text
from src.services.core.name_checks import coach
from src.services.core.name_checks import tekshiruv_group as tg
from src.services.core.name_checks.request_parts import aware
from src.services.core.name_checks.request_text import TAG_RE

logger = logging.getLogger("TekshiruvGroupWatch")

GROUP_POLL_KEY = "tekshiruv_coach_group_last_seen_id"
ASK_PREFIX = "tekshiruv_coach_asked_name:"
ASK_AFTER = timedelta(minutes=3)  # sotuvchi nomni keyingi xabarda yozayotgan boʻlishi mumkin
ASK_BEFORE = timedelta(minutes=60)
PHOTO_BUDGET_SECONDS = 90
POLL_LIMIT = 60


def ask_name_text(first_name: str) -> str:
    """`request_parts.ASK_MARK` shu matndan qidiriladi."""
    return f"{first_name}, qaysi nomni tekshiramiz? Shu xabarga javob qilib nomini yozing."


def _remember_staff(messages: List[Any]) -> None:
    def pick(msg: Any, field: str) -> Any:
        return getattr(msg, field, None) or getattr(getattr(msg, "sender", None), field, None)

    coach.remember_usernames((m.sender_id, pick(m, "username")) for m in messages)
    coach.remember_names((m.sender_id, pick(m, "first_name")) for m in messages)


def needs_question(req: Dict[str, Any], now: datetime) -> bool:
    msg = req["msg"]
    if req["name"] or req["photos"] or req["voice"] or not TAG_RE.search(tg.text_of(msg)):
        return False
    return ASK_AFTER <= aware(now) - aware(msg.date) <= ASK_BEFORE


async def _ask(req: Dict[str, Any], bot: Any, db: Any) -> bool:
    seller = coach._seller_for(getattr(req["msg"], "sender_id", None))
    key = f"{ASK_PREFIX}{req['anchor']}"
    if not seller or await db.get_state(key):
        return False
    await db.set_state(key, "sent")
    try:
        await bot.send_message(
            chat_id=tg.TEKSHIRUV_GROUP_ID, text=ask_name_text(coach._first_name(seller)),
            reply_to_message_id=req["msg"].id,
        )
    except Exception:
        logger.warning("[TEKSHIRUV_GROUP] name question not sent", exc_info=True)
        await db.set_state(key, None)
        return False
    return True


async def poll_tekshiruv_group(*, now: datetime, userbot: Any, bot: Any, db: Any) -> int:
    """Yuborilgan savollar sonini qaytaradi. Birinchi aylanishda faqat oxirgi xabarni eslab qoladi."""
    from src.services.core.crm.team_roster import find_staff
    from src.services.core.name_checks.collector import _staff_ids
    from src.services.core.name_checks.mcp_reader import pick_reader
    from src.services.core.name_checks.photo_names import photo_reader
    from src.time_utils import is_quiet_hours

    if not (coach.enabled() and bot and db) or is_quiet_hours(now):
        return 0
    # Telethon (userbot) yoki Telegram MCP: ikkalasida ham iter_messages bor
    reader = await pick_reader(userbot)
    if reader is None:
        return 0
    messages = [m async for m in reader.iter_messages(tg.TEKSHIRUV_GROUP_ID, limit=POLL_LIMIT)]
    if not messages:
        return 0
    _remember_staff(messages)
    last_seen = int(await db.get_state(GROUP_POLL_KEY) or 0)
    await db.set_state(GROUP_POLL_KEY, max(max(m.id for m in messages), last_seen))
    if not last_seen:
        return 0
    kappan_id = getattr(find_staff(real_text("kappanboy")), "tg_user_id", None)
    requests = tg.build_requests(messages, _staff_ids(kappan_id or 0), kappan_id, tg.kappan_mention())
    waiting, replies = tg.open_requests(messages, requests, kappan_id)
    sent = 0
    for req in waiting:
        if req["anchor"] not in replies and needs_question(req, now):
            sent += await _ask(req, bot, db)
    unread = tg.photos_to_read(messages, waiting)
    if unread:  # ertalabki roʻyxatga tayyor tursin; oʻqilgani saqlanadi
        await photo_reader(reader, db, PHOTO_BUDGET_SECONDS)(unread)
    return sent
