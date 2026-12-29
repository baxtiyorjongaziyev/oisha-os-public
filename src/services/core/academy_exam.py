"""Private practice for released Academy lessons. No customer data or chat text."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.services.core.crm.team_roster import DEFAULT_DB_PATH, get_active_staff

RETRY_SECONDS = 24 * 60 * 60
UZT = timezone(timedelta(hours=5))
ANSWER_HELP = "Javobni /javob 1, /javob 2 yoki /javob 3 shaklida yuboring."


def _setup(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS academy_attempts (
        tg_user_id INTEGER NOT NULL, opened_id INTEGER NOT NULL, day INTEGER NOT NULL,
        answer_id INTEGER, choice INTEGER CHECK(choice BETWEEN 1 AND 3),
        correct INTEGER CHECK(correct IN (0,1)), answered_at INTEGER,
        PRIMARY KEY(tg_user_id, opened_id), UNIQUE(tg_user_id, answer_id))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS academy_one_pending
        ON academy_attempts(tg_user_id) WHERE answer_id IS NULL""")


def _time(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UZT).strftime("%d.%m, %H:%M")


def _question(day: int, retry: bool) -> str:
    from src.services.core.academy_program import lesson

    item = lesson(day)
    heading = "Takrorlash" if retry else "JonBranding Academy"
    options = "\n".join(f"{i}. {s}" for i, s in enumerate(item.choices, 1))
    return (f"{heading} · {day}-dars · {item.title}\n\n{item.question}\n\n"
            f"{options}\n\n{ANSWER_HELP}")


def _answer(db, pending, message_id, choice, now):
    from src.services.core.academy_program import lesson

    if choice not in ("1", "2", "3"):
        return ANSWER_HELP
    if pending is None:
        return "Ochiq savol yoʻq. Savol olish uchun /imtihon yozing."
    item = lesson(pending["day"])
    correct = int(choice) == item.correct
    db.execute("""UPDATE academy_attempts SET answer_id=?, choice=?, correct=?, answered_at=?
        WHERE tg_user_id=? AND opened_id=? AND answer_id IS NULL""",
               (message_id, int(choice), correct, now, pending["tg_user_id"], pending["opened_id"]))
    if correct:
        result = "Toʻgʻri javob."
    else:
        result = (f"Toʻgʻri javob {item.correct}. {item.choices[item.correct - 1]}\n"
                  f"Bu savolni {_time(now + RETRY_SECONDS)} dan qayta ishlashingiz mumkin.")
    return (f"{item.day}-dars · {result}\n\n{item.why}\n\n"
            f"Amaliy mashq\n{item.exercise}\n\n/imtihon — keyingi savol\n/academy — natijangiz")


def _practice(db, uid, mid, command, released, now):
    rows = db.execute("""SELECT * FROM academy_attempts WHERE tg_user_id=?
        ORDER BY opened_id""", (uid,)).fetchall()
    if rows and mid <= (rows[-1]["answer_id"] or rows[-1]["opened_id"]):
        return None
    pending = rows[-1] if rows and rows[-1]["answer_id"] is None else None
    if pending and pending["day"] > released:
        return "Bu savol hali ochilmagan."
    name, *args = command.split()
    if name == "/javob":
        return _answer(db, pending, mid, args[0] if len(args) == 1 else "", now)

    done = {r["day"]: r for r in rows if r["answer_id"] and r["day"] <= released}
    retries = sorted((r["answered_at"] + RETRY_SECONDS, d) for d, r in done.items() if not r["correct"])
    passed = len(done) - len(retries)
    summary = (f"JonBranding Academy · {released} ta dars ochilgan\n"
               f"Toʻgʻri ishlangan testlar — {passed}/{released}\n"
               f"Qayta ishlash kerak — {len(retries)}")
    if retries:
        due, day = retries[0]
        when = "hozir" if due <= now else _time(due)
        summary += f"\nBirinchi takrorlash — {day}-dars, {when}"
    if passed == released:
        return summary + "\nBarcha ochilgan testlarni toʻgʻri ishladingiz."
    if len(done) == released and retries and retries[0][0] > now:
        return summary + "\nKoʻrsatilgan vaqtda /imtihon yozing."
    if name == "/academy":
        if pending:
            summary += f"\nOchiq savol — {pending['day']}-dars"
        return summary + "\n\nSavol olish uchun /imtihon yozing."
    if pending:
        return _question(pending["day"], pending["day"] in done)
    if retries and retries[0][0] <= now:
        day = retries[0][1]
    else:
        day = next((d for d in range(1, released + 1) if d not in done), None)
        if day is None:
            return summary
    db.execute("INSERT INTO academy_attempts(tg_user_id,opened_id,day) VALUES(?,?,?)", (uid, mid, day))
    return _question(day, day in done)


def practice(uid: int, mid: int, command: str, *, path=DEFAULT_DB_PATH) -> str | None:
    """Serialize this staff member's question and answer across bot retries."""
    if uid <= 0 or mid <= 0 or not Path(path).is_file():
        return None
    with closing(sqlite3.connect(path, timeout=4)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        staff = get_active_staff(include_owner=True, db_path=str(path))
        if not any(m.tg_user_id == uid for m in staff):
            return None
        from src.services.core.academy_program import released_day

        released = released_day()
        if not released:
            return "Birinchi savol dars chiqqan kuni Toshkent vaqti bilan 09:00 da ochiladi."
        _setup(db)
        return _practice(db, uid, mid, command, released, int(time.time()))
