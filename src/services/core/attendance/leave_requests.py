"""Xodim egasining shaxsiy chatida soʻragan ruxsatlar va ularning oylik hisobi (HR).

Faqat jamoa roʻyxatidagi xodim bilan egasi orasidagi shaxsiy chat oʻqiladi. Bazaga soʻrov turi,
kuni va egasining javobi yoziladi: xabar matni ham, sababi (masalan, kasallik) ham saqlanmaydi.
Qarorni ``leave_policy`` beradi; hisob kechki davomat xabarining oxirida chiqadi.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from src.services.core.attendance import presence_chat as pc

logger = logging.getLogger(__name__)

OFF, REMOTE, LATE, EARLY = "off", "remote", "late", "early"
PENDING, APPROVED, DENIED = "pending", "approved", "denied"
LABELS = {OFF: "ishga kelmaslik", REMOTE: "uydan ishlash", LATE: "kech kelish", EARLY: "erta ketish"}
DECISIONS = {PENDING: "javob topilmadi", APPROVED: "ruxsat berilgan", DENIED: "rad etilgan"}
MAX_REQUEST, MAX_REPLY = 300, 60
DECIDE_WITHIN = timedelta(hours=12)
# Egasining qoidasi: oyiga bir kun sababli kelmaslik mumkin.
OFF_DAYS_PER_MONTH = 1

_DDL = """CREATE TABLE IF NOT EXISTS attendance_leave_requests (
    telegram_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    message_id INTEGER,
    asked_at INTEGER NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (telegram_id, day, kind))"""

_MAY = r"(?:boʻla|bola|bula|buladi|mumkin|mayli|ruxsat|javob ber)"
_NOT_COMING = (r"(?:bormay|bormiy|boromay|boromiy|boromi|borolmay|borolmiy|bora olma|kelmayman|kelolma|kelolmi"
               r"|kelomay|kelomiy|kelomi|kela olma)")
_COMING = r"(?:boraman|borama|borsam|kelaman|kelsam|qolaman|qolsam|kirib boraman)"
_RULES = (
    (REMOTE, rf"\b(?:uydan|masofadan|onlayn)\s+(?:turib\s+)?ishla(?:yman|sam|sak|b\s+tur\w*).*|\buydan\b.*\bishla\w*.*{_MAY}"),
    (EARLY, rf"\b(?:ketsam|ketaversam|ketversam|ketvursam|ketvorsam|ketaqolsam)\b.*{_MAY}|\bertaroq ketaman\b"),
    (LATE, rf"\bkech(?:roq)?\s+(?:{_COMING})|\b(?:dars\w*|oʻqish\w*|imtihon\w*|obed\w*|tushlik\w*|abed\w*)\b.{{0,40}}\b{_COMING}"
           rf"|\b1[1-9](?:[:.]\d\d)?\s*(?:larda|lada|da|ga)\s+(?:ishga\s+)?{_COMING}"),
    (OFF, rf"\b(?:bugun|ertaga|ishga|ofisga)\b.{{0,40}}\b{_NOT_COMING}|\b(?:dam ol|v[iy]xodnoy)\w*.{{0,40}}(?:{_MAY}|m[oa]?[qk]ch|om[oa][qk]ch)"),
)
_ABOUT_OTHERS = re.compile(r"\b(?:mijoz|klient|uchrashuv|buyurtmachi|dedi|dedilar|dila|didila|dizayner)\w*")
# Bugun va ertadan boshqa kun aniqlanmaydi: notoʻgʻri kunga yozgandan koʻra yozmagan yaxshi.
_OTHER_DAY = re.compile(r"\b(?:indin|kecha\b|keyingi|kelasi|dushanba|seshanba|chorshanba|payshanba|juma|shanba|yakshanba"
                        r"|\d{1,2}\s*-?\s*(?:yanvar|fevral|mart|aprel|may|iyun|iyul|avgust|sentabr|oktabr|noyabr|dekabr))")
_NO = re.compile(r"\b(?:bermay\w*|berolmay\w*|bera olmay\w*|boʻlmaydi|bolmaydi|yoʻq|mumkin emas|ruxsat yoʻq|kelishingiz kerak|keling)\b")
_YES = re.compile(r"^(?:(?:v?a?\s*alaykum\s+assalom|alloh shifo bersin)\W*)?"
                  r"(?:ha+|aha+|ok|okey|xoʻp|hop|xop|boʻladi|boladi|mayli|roziman|ruxsat(?=\W*$|\s+ber(?:aman|dim|ildi)\b))\b")


@dataclass(frozen=True)
class Request:
    day: str
    kind: str
    sent_at: datetime


def classify(text: str) -> str | None:
    """Xodimning gapi ruxsat soʻrovimi va qanday (mijoz yoki boshqa odam haqidagi gap emas)."""
    clean = re.sub(r"\s+", " ", pc._plain(text))
    if not clean or len(clean) > MAX_REQUEST or "http" in clean or _ABOUT_OTHERS.search(clean) or _OTHER_DAY.search(clean):
        return None
    return next((kind for kind, rule in _RULES if re.search(rule, clean)), None)


def decision_of(text: str) -> str | None:
    clean = pc._plain(text)
    if not clean or len(clean) > MAX_REPLY or "?" in clean:
        return None
    if _NO.search(clean):
        return DENIED
    return APPROVED if _YES.match(clean) else None


async def init_table(db: Any) -> None:
    await db.execute(_DDL)
    await db.commit()


async def record(db: Any, *, telegram_id: int, text: str, message_id: int, sent_at: datetime) -> Request | None:
    """Yangi soʻrovni yozadi (shu kun va tur uchun takrori None); ``sent_at`` Toshkent vaqtida boʻlishi kerak."""
    kind = classify(text)
    if kind is None:
        return None
    day = sent_at.date() + timedelta(days=1 if re.search(r"\bertaga\b", pc._plain(text)) else 0)
    await init_table(db)
    if await db.execute("SELECT 1 FROM attendance_leave_requests WHERE telegram_id = ? AND day = ? AND kind = ?",
                        [telegram_id, day.isoformat(), kind]):
        return None
    await db.execute(
        "INSERT OR IGNORE INTO attendance_leave_requests (telegram_id, day, kind, message_id, asked_at)"
        " VALUES (?, ?, ?, ?, ?)", [telegram_id, day.isoformat(), kind, message_id, int(sent_at.timestamp())])
    await db.commit()
    return Request(day.isoformat(), kind, sent_at)


async def save(db: Any, telegram_id: int, day: str, kind: str, decision: str) -> None:
    """Qarorni yozadi va botning "ofisga chiqdingizmi?" savolini unga moslaydi."""
    await db.execute("UPDATE attendance_leave_requests SET decision = ?"
                     " WHERE telegram_id = ? AND day = ? AND kind = ?", [decision, telegram_id, day, kind])
    if kind in (OFF, REMOTE):
        await pc.init_table(db)
        status = pc.OFF if kind == OFF else pc.REMOTE
        if decision == APPROVED:
            await db.execute(
                "INSERT INTO attendance_presence_chat (day, telegram_id, status, asks, unclear, last_ask_at)"
                " VALUES (?, ?, ?, 0, 0, 0) ON CONFLICT (day, telegram_id)"
                " DO UPDATE SET status = excluded.status, unclear = 0", [day, telegram_id, status])
        else:
            await db.execute("DELETE FROM attendance_presence_chat WHERE day = ? AND telegram_id = ? AND status = ?",
                             [day, telegram_id, status])
    await db.commit()


async def decide(db: Any, *, telegram_id: int, text: str, sent_at: datetime,
                 reply_to: int | None = None) -> str | None:
    """Egasining javobi. Reply Oisha qarorini ham oʻzgartiradi; replysiz gap faqat ochiq soʻrovga tegishli."""
    decision = decision_of(text)
    if decision is None:
        return None
    await init_table(db)
    now = int(sent_at.timestamp())
    rows = await db.execute(
        "SELECT day, kind, message_id, decision FROM attendance_leave_requests WHERE telegram_id = ?"
        " AND asked_at BETWEEN ? AND ? ORDER BY asked_at DESC",
        [telegram_id, now - int(DECIDE_WITHIN.total_seconds()), now])
    quoted = [r for r in rows if reply_to and r["message_id"] == reply_to]
    rows = quoted or [r for r in rows if str(r["decision"]) == PENDING]
    if not rows:
        return None
    await save(db, telegram_id, str(rows[0]["day"]), str(rows[0]["kind"]), decision)
    return decision


async def month_lines(db: Any, day: date) -> list[str]:
    """Kechki hisobot uchun: bugungi soʻrovlar va oy boshidan beri har xodimning hisobi."""
    await init_table(db)
    rows = await db.execute(
        "SELECT telegram_id, day, kind, decision FROM attendance_leave_requests"
        " WHERE day BETWEEN ? AND ? ORDER BY day, asked_at", [day.replace(day=1).isoformat(), day.isoformat()])
    lines: list[str] = []
    for person in pc.staff():
        mine = [r for r in rows if int(r["telegram_id"]) == person.telegram_id]
        if not mine:
            continue
        name = html.escape(person.name)
        counts = [f"{LABELS[k]} {n}" for k in LABELS if (n := sum(str(r["kind"]) == k for r in mine))]
        off_days = sum(str(r["kind"]) == OFF and str(r["decision"]) != DENIED for r in mine)
        over = f" ⚠️ oyiga {OFF_DAYS_PER_MONTH} kun qoidasidan koʻp" if off_days > OFF_DAYS_PER_MONTH else ""
        lines.append(f"• {name}: {', '.join(counts)}{over}")
        lines.extend(f"   bugun: {LABELS[str(r['kind'])]}, {DECISIONS[str(r['decision'])]}"
                     for r in mine if str(r["day"]) == day.isoformat())
    return ["", "🗓️ <b>Ruxsat soʻrovlari (oy boshidan)</b>", *lines] if lines else []


async def on_private_message(event: Any) -> None:
    """Telethon: egasi va xodim orasidagi shaxsiy chat, ikkala tomon. Oqimni toʻxtatmaydi."""
    try:
        if not pc.enabled() or not event.is_private or getattr(event.message, "fwd_from", None):
            return
        chat_id = int(event.chat_id or 0)
        person = next((p for p in pc.staff() if p.telegram_id == chat_id), None)
        if person is None:
            return
        from src.database_pool import db_pool
        from src.time_utils import get_local_now

        text = event.message.message or ""
        sent_at = event.message.date.astimezone(get_local_now().tzinfo)
        if event.out:
            await decide(db_pool, telegram_id=chat_id, text=text, sent_at=sent_at,
                         reply_to=getattr(event.message, "reply_to_msg_id", None))
        else:
            request = await record(db_pool, telegram_id=chat_id, text=text,
                                   message_id=int(event.message.id), sent_at=sent_at)
            if request is not None:
                from src.services.core.attendance import leave_policy

                await leave_policy.answer(db_pool, person, request, text, get_local_now())
    except Exception:
        logger.warning("[HR] Ruxsat soʻrovini yozib boʻlmadi.", exc_info=True)
