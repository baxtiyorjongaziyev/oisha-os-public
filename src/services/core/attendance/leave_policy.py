"""Ruxsat soʻroviga Oishaning oʻzi qaror beradi (egasi, 2026-12-28).

Qoida: oyiga bir kun kelmaslik (egasining qoidasi); uydan ishlash, kech kelish va erta ketish
chegaralari boshlangʻich qiymat, muhit oʻzgaruvchisi bilan oʻzgaradi. Chegaradan oshsa rad etiladi,
xodim kasalligini yozgan boʻlsa rad etilmaydi: egasiga qoldiriladi. Javob xodimga botdan boradi
(egasining akkauntidan emas), egasiga har bir qaror xabar qilinadi.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Callable

from src.services.core.attendance import leave_requests as lr, presence_chat as pc

logger = logging.getLogger(__name__)

LIMITS = {lr.OFF: lr.OFF_DAYS_PER_MONTH, lr.REMOTE: 2, lr.LATE: 4, lr.EARLY: 2}
FRESH = timedelta(hours=2)
# Ikki soʻrov bir vaqtda kelsa ham oylik chegara bitta-bitta hisoblanadi.
_one_at_a_time = asyncio.Lock()
_ILL = re.compile(r"kasal|betob|mazam|mazza|shamol|isitma|temperatura|shifoxona|doktor|otravlen|zaharlan")
_ACTION = {lr.OFF: "ishga kelmaslikka", lr.REMOTE: "uydan ishlashga", lr.LATE: "kech kelishga", lr.EARLY: "erta ketishga"}
_ORDER = {lr.OFF: "Ishga keling.", lr.REMOTE: "Ofisga keling.", lr.LATE: "Ishga vaqtida keling.",
          lr.EARLY: "Ish vaqti tugaguncha ishlang."}


def enabled() -> bool:
    return os.getenv("ATTENDANCE_LEAVE_AUTO", "1").strip() == "1"


def limit(kind: str) -> int:
    raw = os.getenv(f"ATTENDANCE_LEAVE_LIMIT_{kind.upper()}", "").strip()
    return int(raw) if raw.isdigit() else LIMITS[kind]


async def _used(db: Any, telegram_id: int, day: str, kind: str) -> int:
    rows = await db.execute(
        "SELECT COUNT(*) AS n FROM attendance_leave_requests WHERE telegram_id = ? AND kind = ?"
        " AND decision = 'approved' AND substr(day, 1, 7) = ? AND day <> ?", [telegram_id, kind, day[:7], day])
    return int(rows[0]["n"])


def _answer(name: str, kind: str, decision: str, when: str, used: int) -> str:
    if decision == lr.APPROVED:
        return f"{name}, {when} {_ACTION[kind]} ruxsat berildi. Bu oy: {used + 1}/{limit(kind)}."
    return (f"{name}, {when} {_ACTION[kind]} ruxsat berilmadi: oyiga {limit(kind)} marta mumkin, "
            f"bu oy {used} marta ishlatilgan. {_ORDER[kind]} Bajara olmasangiz, sababini Baxtiyorjon akaga yozing.")


def _to_employee(telegram_id: int, text: str) -> bool:
    import requests

    from src.settings import settings

    token = settings.BOT_TOKEN.get_secret_value()
    try:
        return requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             json={"chat_id": telegram_id, "text": text}, timeout=20).status_code == 200
    except requests.RequestException:
        return False


def _to_owner(text: str) -> bool:
    from src.schedulers.attendance_summary_scheduler import _send

    return _send(text)


async def answer(db: Any, person: pc.Person, request: lr.Request, text: str, now: datetime, **send: Any) -> str:
    """Yangi soʻrovga qaror beradi (soʻrovlar navbat bilan)."""
    async with _one_at_a_time:
        return await _answer_one(db, person, request, text, now, **send)


async def _answer_one(db: Any, person: pc.Person, request: lr.Request, text: str, now: datetime, *,
                 to_employee: Callable[[int, str], bool] = _to_employee,
                 to_owner: Callable[[str], bool] = _to_owner) -> str:
    """Xodimga xabar yetmasa, soʻrov ochiq qoladi va egasiga aytiladi."""
    if not enabled() or now - request.sent_at > FRESH:
        return lr.PENDING
    kind, day, name = request.kind, request.day, html.escape(person.name)
    used = await _used(db, person.telegram_id, day, kind)
    decision = lr.APPROVED if used < limit(kind) else lr.DENIED
    when = f"{day[8:]}.{day[5:7]} kuni"
    if decision == lr.DENIED and _ILL.search(pc._plain(text)):
        await asyncio.to_thread(to_owner, f"🗓️ {name} {when} {_ACTION[kind]} ruxsat soʻradi. Oylik chegara tugagan, "
                                          "lekin sogʻligi sabab. Qarorni siz bering: xabariga javob yozing.")
        return lr.PENDING
    if not await asyncio.to_thread(to_employee, person.telegram_id,
                                   _answer(person.name, kind, decision, when, used)):
        await asyncio.to_thread(to_owner, f"🗓️ {name} {when} {_ACTION[kind]} ruxsat soʻradi, bot unga yoza olmadi. "
                                          "Javobni oʻzingiz yozing.")
        return lr.PENDING
    current = await db.execute("SELECT decision FROM attendance_leave_requests WHERE telegram_id = ? AND day = ?"
                               " AND kind = ?", [person.telegram_id, day, kind])
    if str(current[0]["decision"]) != lr.PENDING:
        return str(current[0]["decision"])  # egasi shu orada oʻzi javob berdi: uning qarori qoladi
    await lr.save(db, person.telegram_id, day, kind, decision)
    verdict = "ruxsat berdim" if decision == lr.APPROVED else "ruxsat bermadim"
    count = used + (decision == lr.APPROVED)
    await asyncio.to_thread(to_owner, f"🗓️ {name}: {when} {_ACTION[kind]} {verdict} (bu oy {count}/{limit(kind)}). "
                                      "Oʻzgartirish uchun xodimning xabariga reply qilib «boʻladi» yoki «yoʻq» deb yozing.")
    return decision
