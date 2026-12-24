"""Dars jadvali bor xodim (staff_schedule) uchun davomat vaqtlari.

Bazadagi umumiy 10:00–19:00 grafik oʻrniga shu kungi birinchi ofis blokining boshi va
oxirgi ofis blokining oxiri olinadi. Darsga ketgan xodim "ketdi" yoki "obeddan qaytmadi"
deb belgilanmaydi.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta

from src.services.core.attendance import repo, rules
from src.services.core.crm.team_roster import CANONICAL_STAFF
from src.services.core.staff_schedule import SCHEDULES, Block

TRAVEL = timedelta(minutes=45)  # dars joyi va ofis orasidagi yoʻl
AFTER_CLASS_SLACK_MIN = 10  # darsdan toʻgʻri ofisga kelgan kuni yoʻldagi kechikish uchun
RETURN_SLACK = timedelta(minutes=30)  # transport kechiksa ham "ketdi" qoʻyilmasin


def _blocks(telegram_id, day: date) -> list[Block]:
    for m in CANONICAL_STAFF:
        if m.tg_user_id is not None and str(m.tg_user_id) == str(telegram_id):
            return SCHEDULES.get(m.slug, {}).get(day.weekday(), [])
    return []


def apply(shift: rules.Shift, telegram_id, day: date) -> rules.Shift:
    office = [b for b in _blocks(telegram_id, day) if b[0] == "office"]
    if not office:
        return shift
    return replace(shift, start=time.fromisoformat(office[0][1]), end=time.fromisoformat(office[-1][2]),
                   slack_minutes=AFTER_CLASS_SLACK_MIN if starts_with_class(telegram_id, day) else 0)


def starts_with_class(telegram_id, day: date) -> bool:
    """Shu kuni ish ofisdan emas, darsdan keyin boshlanadi."""
    blocks = _blocks(telegram_id, day)
    return bool(blocks) and blocks[0][0] == "class"


def away_for_class(telegram_id, now_local: datetime) -> bool:
    """Darsda yoki yoʻlda va bugun ofisga qaytishi kutilyapti."""
    blocks = _blocks(telegram_id, now_local.date())
    now = now_local.replace(tzinfo=None)

    def at(hhmm: str) -> datetime:
        return datetime.combine(now.date(), time.fromisoformat(hhmm))

    return any(
        cur[0] == "class" and nxt[0] == "office" and at(cur[1]) - TRAVEL <= now < at(nxt[1]) + RETURN_SLACK
        for cur, nxt in zip(blocks, blocks[1:])
    )


async def telegram_id(db, employee_id: int):
    row = await repo.one(db, "SELECT telegram_id FROM employees WHERE id = ?", [employee_id])
    return None if row is None else row["telegram_id"]


async def shift_for(db, employee_id: int, day: str) -> rules.Shift:
    shift = rules.shift_from_row(await repo.employee_shift(db, employee_id, day))
    return apply(shift, await telegram_id(db, employee_id), date.fromisoformat(day))
