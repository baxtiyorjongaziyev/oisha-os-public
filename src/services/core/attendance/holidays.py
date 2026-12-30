"""Oʻzbekistondagi bayram va dam olish kunlari (egasi, 2026-12-30).

Rasmiy kunlar shu yerda, rahbarning qarori ("dam olamiz" yoki "ishlaymiz") bazada saqlanadi va
rasmiy kundan ustun turadi. Qarorni ``holiday_talk`` suhbatda bilib oladi.

Manba: Mehnat kodeksining 208-moddasi va PF-257 farmoni (24.12.2025, president.uz/uz/lists/view/8832).
"""
from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any, Iterator, Optional

from src.services.core.attendance import audit, rules

OFF, WORK = "off", "work"
# Undan oldingi kunlar qanday hisoblangan boʻlsa, shunday qoladi (oylik hisobi oʻzgarmasin).
SINCE = date(2026, 12, 31)

_FIXED = {
    (1, 1): "Yangi yil", (3, 8): "Xotin-qizlar kuni", (3, 21): "Navroʻz", (5, 9): "Xotira va qadrlash kuni",
    (9, 1): "Mustaqillik kuni", (10, 1): "Oʻqituvchi va murabbiylar kuni", (12, 8): "Konstitutsiya kuni",
}
# Farmon bilan berilgan qoʻshimcha kunlar. Yangi yildagi farmonni rahbar suhbatda aytadi.
_EXTRA = {date(2026, 12, 31): "Yangi yil arafasi"}
_FITR, _ADHA = "Ramazon hayiti", "Qurbon hayiti"
# Eʼlon qilingan taxmin; boshqa yillar hisoblanadi. Ikkalasi ham bir kunga surilishi mumkin.
_EID_FORECAST = {date(2027, 3, 9): _FITR, date(2027, 5, 16): _ADHA}

MONTHS = ("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr")
WEEKDAYS = ("dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba")


def days_between(start: date, end: date) -> Iterator[date]:
    return (start + timedelta(days=n) for n in range((end - start).days + 1))


def _hijri(year: int, month: int, day: int) -> date:
    """Jadval boʻyicha qamariy sana (haqiqiysidan bir kun farq qilishi mumkin)."""
    return date.fromordinal((11 * year + 3) // 30 + 354 * year + 30 * month - (month - 1) // 2 + day + 226_630)


def _eid(day: date) -> Optional[str]:
    if any(day.year == known.year for known in _EID_FORECAST):
        return _EID_FORECAST.get(day)
    near = (day.year - 622) * 33 // 32
    for year in range(near - 1, near + 3):
        for month, first, name in ((10, 1, _FITR), (12, 10, _ADHA)):
            if _hijri(year, month, first) == day:
                return name
    return None


def _named(day: date) -> Optional[str]:
    return _EXTRA.get(day) or _FIXED.get((day.month, day.day)) or _eid(day)


def official(day: date) -> Optional[str]:
    """Rasmiy dam olish kunining nomi yoki None. Oddiy yakshanba bayram emas."""
    if day < SINCE:
        return None
    if name := _named(day):
        return name
    # Yakshanbaga tushgan bayram keyingi ish kuniga koʻchadi (208-modda).
    before = day - timedelta(days=1)
    while _named(before) and before.isoweekday() != 7:
        before -= timedelta(days=1)
    return _named(before) if before.isoweekday() == 7 else None


def approximate(day: date) -> bool:
    return official(day) in (_FITR, _ADHA)


async def decisions(db: Any, start: date, end: date) -> dict[date, str]:
    rows = await db.execute("SELECT day, status FROM attendance_day_decisions WHERE day BETWEEN ? AND ?",
                            [start.isoformat(), end.isoformat()])
    return {date.fromisoformat(str(r["day"])): str(r["status"]) for r in rows}


async def decide(db: Any, days: dict[date, str], *, source: str) -> None:
    """Rahbar aytgan kunlar. Oxirgi gapi amal qiladi."""
    for day, status in days.items():
        await db.execute(
            "INSERT INTO attendance_day_decisions (day, status, source, decided_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (day) DO UPDATE SET status = excluded.status, source = excluded.source,"
            " decided_at = excluded.decided_at", [day.isoformat(), status, source, int(time.time())])
        await audit.log(db, actor="owner", action="day_decided", entity="work_day", entity_id=day.isoformat(),
                        details={"status": status, "source": source})
    await db.commit()


async def calendar(db: Any, start: date, end: Optional[date] = None) -> rules.Calendar:
    """Davomat qoidalari uchun kalendar: rasmiy kunlar va rahbarning qarorlari."""
    end = end or start
    said = await decisions(db, start, end)
    return rules.Calendar(holidays=frozenset(
        day for day in days_between(start, end)
        if said.get(day, OFF if official(day) else WORK) == OFF))


def say(day: date) -> str:
    return f"{day.day}-{MONTHS[day.month - 1]}"


def say_all(days: list[date]) -> str:
    names = [say(day) for day in sorted(days)]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} va {names[-1]}"
