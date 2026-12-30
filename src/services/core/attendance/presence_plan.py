"""Davomatni kimdan, qachon va qayerda soʻrash (owner, 2026-12-23).

Soat 09:00 dan (ish 10:00 da boshlanadi) hali belgisi yoʻq xodim bilan shaxsiy chatda suhbat
boshlanadi. Javob boʻlmasa qadamlar sekin oʻzgaradi: hol-ahvol → ofisga chiqqanmi → sotuv
guruhidagi oʻz mavzusi → rahbarga xabar.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from src.services.core.attendance import (
    class_hours, holidays, presence_chat as pc, presence_others, presence_talk, repo, rules,
)

ASK_BEFORE = timedelta(minutes=60)
ASK_BEFORE_AFTER_CLASS = timedelta(minutes=30)  # undan oldin xodim hali darsda
ASK_WINDOW = timedelta(hours=4)
GAP_BETWEEN_PEOPLE_S = 5 * 60  # hammaga birdan emas, birma-bir
SOFT_RETRY_S = 20 * 60
RETRY_S = 40 * 60

GREET, ASK, TOPIC, FOLLOW_UP, GIVE_UP = "greet", "ask", "topic", "follow_up", "give_up"


@dataclass(frozen=True)
class Step:
    person: pc.Person
    kind: str
    status: Optional[str] = None  # None: bugun hali gaplashilmagan


async def work_start(db, person: pc.Person, now: datetime) -> Optional[datetime]:
    """Hozir shu xodimdan soʻrash kerak boʻlsa ish boshlanish vaqti, aks holda None."""
    day = now.date()
    emp = await repo.employee_by_telegram(db, str(person.telegram_id))
    if emp is None:
        return None
    emp_id, iso = int(emp["id"]), day.isoformat()
    shift = await class_hours.shift_for(db, emp_id, iso)
    start, end = shift.window(day)
    if not rules.is_required_day(shift, day, await holidays.calendar(db, day)):
        return None
    before = ASK_BEFORE_AFTER_CLASS if class_hours.starts_with_class(person.telegram_id, day) else ASK_BEFORE
    if not start - before <= now < min(end, start + ASK_WINDOW):
        return None
    if any(int(c["employee_id"]) == emp_id for c in await repo.day_corrections(db, iso, iso)):
        return None
    return None if await repo.confirmed_exists(db, emp_id, iso, "check_in") else start


def _due(row, chat: presence_talk.Chat, ts: int) -> Optional[str]:
    """Shu xodim bilan keyingi qadam; vaqti kelmagan yoki kerak boʻlmasa None."""
    if row is None:
        return GREET
    if row["status"] in pc._FINAL:
        return None
    quiet = ts - max(int(row["last_ask_at"]), chat.said_at)
    if row["status"] != pc.ASKED:  # javob bergan: bir marta qayta soʻraladi, keyin kechki hisobotda koʻrinadi
        return FOLLOW_UP if not chat.followed_up and quiet >= RETRY_S else None
    # Shaxsiy chatga yozib boʻlmasa, savol birinchi kundan mavzuga tushadi: bitta qadam kam.
    stage = int(row["asks"]) + int(chat.unreachable)
    kind = ASK if stage <= 1 else TOPIC if stage == 2 else GIVE_UP
    return kind if quiet >= (SOFT_RETRY_S if kind == ASK else RETRY_S) else None


async def next_step(db, now: datetime, people: list[pc.Person]) -> Optional[Step]:
    """Hozir qilinadigan bitta ish. Bir chaqiruvda koʻpi bilan bitta odam."""
    day, ts = now.date().isoformat(), int(now.timestamp())
    last = await repo.one(db, "SELECT MAX(last_ask_at) AS t FROM attendance_presence_chat WHERE day = ?", [day])
    if last is not None and last["t"] and ts - int(last["t"]) < GAP_BETWEEN_PEOPLE_S:
        return None
    # Masofadan ishlaydigan xodimdan "ofisdamisiz" soʻralmaydi.
    rows = [(p, await pc.get(db, day, p.telegram_id)) for p in people if not presence_others.is_remote(p)]
    for person, row in sorted(rows, key=lambda pair: pair[1] is not None):  # avval hali gaplashilmaganlar
        kind = _due(row, await presence_talk.load(db, day, person.telegram_id), ts)
        start = await work_start(db, person, now) if kind else None
        if start is None:
            continue
        status = None if row is None else row["status"]
        if status == pc.ON_WAY and now < start:
            continue  # "10 da boraman" degan odamdan 10 gacha soʻralmaydi
        return Step(person, kind, status)
    return None
