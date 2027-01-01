"""09:30 (Toshkent) da Kappanboy topiciga roʻyxat yuboradigan ish. Kuniga bir marta."""
from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, List, Optional, Set, Tuple

from src.private_identity import real_text
from src.services.core.name_checks import digest as nd
from src.services.core.name_checks.collector import pending_checks
from src.services.core.name_checks.mcp_reader import pick_reader
from src.services.core.name_checks.models import EXPERT, NameCheck
from src.services.core.name_checks.photo_names import photo_reader
from src.services.core.name_checks.tekshiruv_group import group_pending, merge_unique

logger = logging.getLogger("NameCheckJob")


def is_send_window(now: datetime) -> bool:
    return now.hour == nd.SEND_HOUR and nd.SEND_MINUTE <= now.minute < nd.SEND_MINUTE + 15


LEASE_MINUTES = 10
PHOTO_BUDGET_SECONDS = 180
SELF = "Oisha"  # oʻzi aniqlagan javoblar shu nom bilan saqlanadi


def _claimed(state: Any, now: datetime) -> bool:
    """Bugungi roʻyxat yuborilgan yoki hozir yigʻilayotgan boʻlsa True."""
    if not state:
        return False
    if isinstance(state, dict) and state.get("status") == "collecting":
        try:
            started = datetime.fromisoformat(str(state.get("at")))
        except ValueError:
            return False
        return (now - started).total_seconds() < LEASE_MINUTES * 60
    return True


def enabled() -> bool:
    return os.getenv("NAME_CHECK_DIGEST_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


async def _collect(
    reader: Any, db: Any, now: datetime, photos: Optional[Any] = None,
) -> Tuple[List[NameCheck], Set[str]]:
    """(kutayotgan soʻrovlar, javobi topilganlar kaliti). Faqat oʻqiydi, topilgan javobni esa saqlaydi.

    Sotuv guruhi va mijoz guruhlaridagi javob bir marta topilsa bas: guruh keyin jim qolib,
    chatlar roʻyxatidan tushib ketsa ham, nom roʻyxatga qaytmaydi.
    """
    from src.schedulers.remote_staff_checkin_scheduler import SALES_GROUP_ID
    from src.services.core.crm.team_roster import find_staff

    kappan_id = find_staff(real_text("kappanboy")).tg_user_id
    done = await nd.get_done(db)
    answered: Set[str] = set()
    items = await pending_checks(reader, SALES_GROUP_ID, kappan_id, now, done, answered)
    if answered:
        await nd.mark_done(db, sorted(answered), SELF, now)
    # Sotuvchilar nomni asosan “Umumiy tekshiruv” guruhiga yozadi: u ham oʻqiladi
    extra = await group_pending(reader, kappan_id, now, done, photos, answered)
    return merge_unique(items, extra), answered


async def recheck(db: Any, keys: List[str], now: datetime, userbot: Any = None) -> List[int]:
    """Yuborilgan roʻyxatni Telegramdan qayta tekshiradi: javobi topilgan raqamlar (1 dan boshlab)."""
    reader = await pick_reader(userbot)
    if reader is None:
        raise RuntimeError("no Telegram reader")
    _, answered = await _collect(reader, db, now)
    known = answered | set(await nd.get_done(db))
    found = [n for n, key in enumerate(keys, 1) if known & set(key.split("|"))]
    # Birlashtirilgan nusxalardan biriga javob berilgan boʻlsa, qolgani ham yopiladi
    fresh = [part for n in found for part in keys[n - 1].split("|") if part not in known or part in answered]
    if fresh:
        await nd.mark_done(db, fresh, SELF, now)
    return found


async def run_name_check_digest(*, now: datetime, userbot: Any, bot: Any, db: Any) -> bool:
    """Yuborilsa True. Telegram faqat oʻqiladi (userbot yoki Telegram MCP); xabarni Oisha boti yuboradi."""
    if not (enabled() and is_send_window(now) and bot and db):
        return False
    from src.schedulers.remote_staff_checkin_scheduler import SALES_GROUP_ID
    from src.services.core.crm.team_roster import find_staff

    sent_key = f"{nd.SENT_PREFIX}{now:%Y-%m-%d}"
    if _claimed(await db.get_state(sent_key), now):
        return False
    # Yuborishdan oldin belgilaymiz: keyingi aylanish takror yubormasin. Restartda qolib ketgan
    # "collecting" belgisi LEASE_MINUTES dan keyin eskiradi va qayta urinish mumkin boʻladi.
    await db.set_state(sent_key, {"status": "collecting", "at": now.isoformat()})
    kappan = find_staff(real_text("kappanboy"))
    try:
        reader = await pick_reader(userbot)
        if reader is None:
            raise RuntimeError("no Telegram reader")
        items, _ = await _collect(reader, db, now, photo_reader(reader, db, PHOTO_BUDGET_SECONDS))
        items.sort(key=lambda i: (i.kind != EXPERT, i.since))
    except Exception:
        logger.error("[NAME_CHECK] collect failed", exc_info=True)
        await db.set_state(sent_key, None)  # oyna ichida keyingi aylanishda qayta urinadi
        return False
    text = nd.format_digest(items, now, mention=kappan.tg_username or real_text("@kappan_kappayo"))
    if not text:
        await db.set_state(sent_key, {"status": "empty"})
        return False
    try:
        sent = await bot.send_message(
            chat_id=SALES_GROUP_ID, text=text, message_thread_id=nd.KAPPANBOY_TOPIC_ID,
            parse_mode="HTML", disable_web_page_preview=True,
        )
    except Exception:
        logger.error("[NAME_CHECK] send failed", exc_info=True)
        await db.set_state(sent_key, None)
        return False
    message_id = int(getattr(sent, "message_id", 0) or 0)
    await nd.remember_message(db, SALES_GROUP_ID, message_id, [i.key for i in nd.shown_items(items)])
    await db.set_state(sent_key, {"status": "sent", "message_id": message_id, "count": len(items)})
    logger.info("[NAME_CHECK] digest sent: %d items", len(items))
    return True
