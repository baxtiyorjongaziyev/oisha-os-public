"""Ertalabki roʻyxat: matn, yuborish (kuniga bir marta) va bajarilganlarni saqlash."""
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.private_identity import real_text
from src.services.core.name_checks.models import EXPERT, NameCheck

logger = logging.getLogger("NameCheckDigest")

KAPPANBOY_TOPIC_ID = 17141  # Sotuv guruhi, "Kappanboy leads" topici
SEND_HOUR, SEND_MINUTE = 9, 30
DONE_KEY = "name_check_done"
SENT_PREFIX = "name_check_digest_sent:"
MSG_PREFIX = "name_check_digest_msg:"
MAX_ITEMS = 30  # Telegram xabari 4096 belgidan oshmasin
ACTIVITY_ITEMS = 15  # roʻyxat bundan uzun boʻlsa, faoliyat yozilmaydi (sigʻishi uchun)
_done_lock = asyncio.Lock()  # belgilash oʻqib-yozadi: ikkitasi bir vaqtda ketsa, biri yoʻqolardi
_KIND_TITLES = {EXPERT: "🔎 Ekspert tekshiruvi (pullik)", "umumiy": "📝 Umumiy tekshiruv"}


def _days(item: NameCheck, now: datetime) -> int:
    return max(0, (now.date() - item.since.date()).days)


def _line(n: int, item: NameCheck, now: datetime, activity: bool = True) -> str:
    name = html.escape(item.name)
    if item.link:
        name = f'<a href="{html.escape(item.link)}">{name}</a>'
    if activity and item.activity:
        name += f" ({html.escape(item.activity)})"
    days = _days(item, now)
    wait = "bugun berilgan" if days == 0 else f"{days} kundan beri kutmoqda"
    seller = item.seller if item.seller != "nomaʼlum" else "sotuvchi koʻrsatilmagan"
    return f"{n}. {name}. {html.escape(seller)}, {item.since:%d.%m} dan, {wait}"


def shown_items(items: List[NameCheck]) -> List[NameCheck]:
    """Xabarda chiqadigan tartib (ekspert avval), koʻpi bilan MAX_ITEMS ta. Raqamlar shu tartibda."""
    ordered = [i for i in items if i.kind == EXPERT] + [i for i in items if i.kind != EXPERT]
    return ordered[:MAX_ITEMS]


def format_digest(items: List[NameCheck], now: datetime, mention: str = real_text("@kappan_kappayo")) -> Optional[str]:
    if not items:
        return None
    shown = shown_items(items)
    lines = [f"{mention}, bugun javob kutayotgan nomlar: {len(items)} ta"]
    if len(shown) < len(items):
        lines[0] += f" (eng eskilaridan {len(shown)} tasi koʻrsatilgan)"
    n = 0
    for kind in (EXPERT, "umumiy"):
        group = [i for i in shown if (i.kind == EXPERT) == (kind == EXPERT)]
        if not group:
            continue
        lines += ["", f"<b>{_KIND_TITLES[kind]}</b>"]
        for item in group:
            n += 1
            lines.append(_line(n, item, now, activity=len(shown) <= ACTIVITY_ITEMS))
    lines += ["", "Javob berganingizni belgilash uchun shu xabarga raqamini yozing, masalan: 1, 3"]
    return "\n".join(lines)


def parse_done_numbers(text: str, total: int) -> List[int]:
    nums = []
    for raw in re.findall(r"\d+", text or ""):
        n = int(raw)
        if 1 <= n <= total and n not in nums:
            nums.append(n)
    return nums


async def get_done(db: Any) -> Dict[str, Any]:
    try:
        value = await db.get_state(DONE_KEY)
    except Exception:
        logger.warning("[NAME_CHECK] done state read failed", exc_info=True)
        return {}
    return value if isinstance(value, dict) else {}


async def mark_done(db: Any, keys: List[str], actor: str, now: datetime) -> None:
    """Belgilarni qoʻshadi. Baza oʻqilmasa xato koʻtaradi: aks holda eski belgilar oʻchib ketardi."""
    async with _done_lock:
        value = await db.get_state(DONE_KEY)
        done = value if isinstance(value, dict) else {}
        for key in keys:
            for part in key.split("|"):  # birlashtirilgan nusxalar (tekshiruv_group.merge_unique)
                done[part] = {"by": actor, "at": now.isoformat()}
        await db.set_state(DONE_KEY, done)


async def remember_message(db: Any, chat_id: int, message_id: int, keys: List[str]) -> None:
    await db.set_state(f"{MSG_PREFIX}{int(chat_id)}:{int(message_id)}", {"keys": keys})


async def load_message(db: Any, chat_id: int, message_id: int) -> Optional[Dict[str, Any]]:
    try:
        state = await db.get_state(f"{MSG_PREFIX}{int(chat_id)}:{int(message_id)}")
    except Exception:
        return None
    return state if isinstance(state, dict) and state.get("keys") else None
