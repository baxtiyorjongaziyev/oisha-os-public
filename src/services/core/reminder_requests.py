"""Xodim Oisha botiga shaxsan "menga eslat" deb yozganda haqiqiy eslatma qoʻyish.

Avval Oisha bunday soʻrovga faqat chiroyli "Eslatma oʻrnatish" kartasi yozardi,
lekin hech qayerga saqlamasdi, shuning uchun vaqti kelganda hech narsa kelmasdi.
Endi soʻrov AI agentga yetmasdan shu yerda ushlanadi:

1. vaqt matndan aniqlanadi ("2 soatdan keyin", "30 minutdan keyin",
   "ertaga soat 11 da"); aniqlanmasa ``sales_reminders`` dagi LLM ajratuvchi ishlaydi;
2. eslatma ``sales_reminders`` jadvaliga yoziladi — ``sales_reminder_loop`` har daqiqada
   vaqti kelganini shu chatga yuboradi;
3. xabarda amoCRM lid havolasi yoki ``#raqam`` boʻlsa, oʻsha lidga vazifa ham qoʻyiladi;
4. foydalanuvchiga aniq vaqt bilan (Toshkent vaqti) tasdiq qaytadi.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from src.services.core import sales_reminders as sr
from src.time_utils import get_local_now

logger = logging.getLogger("ReminderRequests")

_APOSTROPHES = re.compile(r"['ʻʼ’‘`]")
_URL_RE = re.compile(r"https?://\S+")
_REQUEST_RE = re.compile(
    r"eslat|esimga sol|esimga sal|yodimga sol|bildirishnoma|remind|напомн", re.I
)
_LIST_RE = re.compile(r"eslatma\w*\s+(qani|royxat|qaysi|bormi|nechta)|eslatmalarim", re.I)
_CANCEL_RE = re.compile(r"(eslatma\w*).{0,20}(bekor|ochir|kerakmas|kerak emas)", re.I)

_NUM_WORDS = {
    "bir": 1, "ikki": 2, "uch": 3, "tort": 4, "besh": 5, "olti": 6,
    "yetti": 7, "sakkiz": 8, "toqqiz": 9, "on": 10, "yarim": 0.5,
}
_NUM = r"(\d+(?:[.,]\d+)?|" + "|".join(_NUM_WORDS) + r")"
_HALF_HOUR_RE = re.compile(r"yarim\s+soat\w*\s+(?:keyin|song|otib)", re.I)
_CLOCK_RE = re.compile(r"(?:soat\s*(\d{1,2})(?:[:.](\d{2}))?|\b(\d{1,2})[:.](\d{2})\b)", re.I)
_EVENING_RE = re.compile(r"kechqurun|kechki|tushdan keyin|kunduzi", re.I)
_DATE_RE = re.compile(
    r"\b\d{1,2}[/-]\d{1,2}\b|\b\d{1,2}\.\d{1,2}\.\d{2,4}\b|\b\d{1,2}\s*-?\s*(?:yanvar|fevral|mart|aprel|may|iyun|iyul|avgust|"
    r"sentabr|oktabr|noyabr|dekabr)|dushanba|seshanba|chorshanba|payshanba|juma|shanba|yakshanba",
    re.I,
)
_MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul",
           "avgust", "sentabr", "oktabr", "noyabr", "dekabr"]


def _norm(text: str) -> str:
    return _URL_RE.sub(" ", _APOSTROPHES.sub("", (text or "").lower()))


def looks_like_request(text: str) -> bool:
    return bool(_REQUEST_RE.search(_APOSTROPHES.sub("", text or "")))


def _number(token: str) -> Optional[float]:
    token = token.lower()
    if token in _NUM_WORDS:
        return float(_NUM_WORDS[token])
    try:
        return float(token.replace(",", "."))
    except ValueError:
        return None


_PIECE_RE = re.compile(r"\b" + _NUM + r"\s*(soat|minut|daqiqa|min)\w*(\s+yarim)?", re.I)
# Faqat "keyin" dan oldin ketma-ket turgan muddat qismlari: "1 soat 30 minutdan keyin".
# "2 soatlik uchrashuvni 30 minutdan keyin" da "2 soatlik" qoʻshilmaydi.
_COMBO_RE = re.compile(
    r"((?:\b(?:\d+(?:[.,]\d+)?|" + "|".join(_NUM_WORDS) + r")\s*(?:soat|minut|daqiqa|min)\w*"
    r"(?:\s+yarim\w*)?\s*[,;]?\s*(?:va\s+)?)+)(?:keyin|song|otib|otgach)\b",
    re.I,
)


def _relative(text: str, now: datetime) -> Optional[datetime]:
    """ "2 soatdan keyin", "1 soat 30 minutdan keyin", "yarim soatdan keyin"."""
    if _HALF_HOUR_RE.search(text):
        return now + timedelta(minutes=30)
    combo = _COMBO_RE.search(text)
    if not combo:
        return None
    minutes = 0.0
    for m in _PIECE_RE.finditer(combo.group(1)):
        value = _number(m.group(1)) or 0
        unit = 60 if m.group(2).lower().startswith("soat") else 1
        minutes += value * unit + (30 if m.group(3) and unit == 60 else 0)
    if minutes <= 0:
        return None
    return now + timedelta(minutes=minutes)


def _absolute(text: str, now: datetime) -> Optional[datetime]:
    if _DATE_RE.search(text):
        return None  # aniq sana yoki hafta kuni — LLM hal qiladi
    m = _CLOCK_RE.search(text)
    if not m:
        return None
    hour = int(m.group(1) or m.group(3))
    minute = int(m.group(2) or m.group(4) or 0)
    if _EVENING_RE.search(text) and hour < 12:
        hour += 12
    if hour > 23 or minute > 59:
        return None
    day = now
    if "indinga" in text:
        day = now + timedelta(days=2)
    elif "ertaga" in text:
        day = now + timedelta(days=1)
    at = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at <= now and "ertaga" not in text and "indinga" not in text:
        at += timedelta(days=1)  # "soat 9 da" — bugun oʻtib ketgan boʻlsa, ertaga
    return at


def parse_when(text: str, now: datetime) -> Optional[datetime]:
    """Matndagi aniq vaqtni topadi. Topilmasa ``None`` (unda LLM ishlatiladi)."""
    t = _norm(text)
    return _relative(t, now) or _absolute(t, now)


def format_when(at: datetime, now: datetime) -> str:
    if at.date() == now.date():
        day = "bugun"
    elif at.date() == (now + timedelta(days=1)).date():
        day = "ertaga"
    else:
        day = f"{at.day}-{_MONTHS[at.month - 1]}"
    return f"{day} soat {at:%H:%M}"


@dataclass
class ReminderRequest:
    chat_id: int
    thread_id: Optional[int]
    message_id: int
    user_id: int
    user_name: str
    text: str
    replied_text: str = ""


async def _build(req: ReminderRequest, now: datetime) -> list[sr.Reminder]:
    at = parse_when(req.text, now)
    if at is not None:
        if at <= now or at > now + timedelta(days=sr.MAX_AHEAD_DAYS):
            return []
        text = req.text.strip()
        if req.replied_text.strip():
            text = f"{text} (javob berilgan xabar: {req.replied_text.strip()[:200]})"
        return [sr.Reminder(at, text[:500])]
    return await sr.extract_reminders(req.text, req.replied_text, req.user_name, now=now)


async def _list_pending(user_id: int, now: datetime) -> str:
    from src.database_pool import db_pool

    await sr._ensure_table(db_pool)
    rows = await db_pool.execute(
        "SELECT remind_at, text FROM sales_reminders WHERE user_id = ? AND status = 'pending' "
        "ORDER BY remind_at LIMIT 10", [user_id],
    )
    if not rows:
        return "Hozir sizda kutilayotgan eslatma yoʻq."
    tz = now.tzinfo
    lines = ["⏰ Kutilayotgan eslatmalaringiz:"]
    for row in rows:
        at = datetime.fromtimestamp(int(row[0]), tz)
        lines.append(f"• {format_when(at, now)} — {str(row[1])[:120]}")
    return "\n".join(lines)


async def _cancel_latest(user_id: int) -> str:
    from src.database_pool import db_pool

    await sr._ensure_table(db_pool)
    rows = await db_pool.execute(
        "SELECT id, text FROM sales_reminders WHERE user_id = ? AND status = 'pending' "
        "ORDER BY created_at DESC LIMIT 1", [user_id],
    )
    if not rows:
        return "Bekor qiladigan eslatma topilmadi."
    await db_pool.execute("UPDATE sales_reminders SET status = 'cancelled' WHERE id = ?", [rows[0][0]])
    await db_pool.commit()
    return f"🗑 Eslatma bekor qilindi: {str(rows[0][1])[:120]}"


def _confirmation(reminders: list[sr.Reminder], now: datetime, lead_id: Optional[int],
                  crm_ok: Optional[bool]) -> str:
    lines = []
    for r in reminders:
        note = " (vaqtni men tanladim, aniq aytilmagan)" if r.inferred else ""
        lines.append(f"✅ Eslatma qoʻyildi: {format_when(r.remind_at, now)} da shu chatga yozaman{note}.")
    lines.append(f"📝 {reminders[0].text[:200]}")
    if lead_id and crm_ok:
        lines.append(f"🧾 AmoCRM #{lead_id} lidiga vazifa ham qoʻyildi.")
    elif lead_id:
        lines.append(f"⚠️ AmoCRM #{lead_id} lidiga vazifa qoʻyib boʻlmadi, lekin Telegramda albatta eslataman.")
    return "\n".join(lines)


async def handle(req: ReminderRequest, now: Optional[datetime] = None) -> Optional[str]:
    """Eslatma soʻrovi boʻlsa, uni bajarib tasdiq matnini (oddiy matn) qaytaradi; aks holda ``None``."""
    if os.getenv("SALES_REMINDERS", "1") != "1" or not looks_like_request(req.text):
        return None
    now = now or get_local_now()
    norm = _norm(req.text)
    try:
        if _CANCEL_RE.search(norm):
            return await _cancel_latest(req.user_id)
        if _LIST_RE.search(norm):
            return await _list_pending(req.user_id, now)
        reminders = await _build(req, now)
        if not reminders:
            return ("Eslatma qoʻyishim mumkin, faqat vaqtini aniq yozing. Masalan: "
                    "«2 soatdan keyin Muhabbat opaga qoʻngʻiroq qilishni eslat» yoki "
                    "«ertaga soat 11 da eslat».")
        lead_id = sr.extract_lead_id(req.replied_text, req.text)
        await sr.save_reminders(chat_id=req.chat_id, thread_id=req.thread_id,
                                message_id=req.message_id, user_id=req.user_id,
                                user_name=req.user_name, lead_id=lead_id, reminders=reminders)
        crm_ok = None
        if lead_id:
            due = reminders[0].call_at or reminders[0].remind_at
            crm_ok, reason = await sr._create_crm_task(lead_id, due, reminders[0].text)
            if not crm_ok:
                logger.warning("[REMINDER-REQ] amoCRM vazifa xatosi lead=%s: %s", lead_id, reason)
        logger.info("[REMINDER-REQ] user=%s chat=%s eslatma=%s ta, ts=%s", req.user_id,
                    req.chat_id, len(reminders), int(time.time()))
        return _confirmation(reminders, now, lead_id, crm_ok)
    except Exception:
        logger.error("[REMINDER-REQ] eslatma qoʻyishda xato", exc_info=True)
        return "⚠️ Eslatmani saqlashda xatolik boʻldi. Iltimos, bir daqiqadan keyin qayta yozing."


def is_staff(user_id: Optional[int]) -> bool:
    """Eslatma faqat jamoa aʼzolari va egalar uchun (mijozlar uchun emas)."""
    if not user_id:
        return False
    try:
        from src.settings import settings

        if int(user_id) == int(settings.OWNER_ID or 0) or int(user_id) in set(settings.WHITELIST_IDS or []):
            return True
        from src.services.core.daily_priority.team import find_member

        return find_member(int(user_id)) is not None
    except Exception:
        logger.debug("[REMINDER-REQ] is_staff tekshiruvi xato", exc_info=True)
        return False


def request_from_message(message, user_name: str, text: str) -> ReminderRequest:
    """aiogram yoki python-telegram-bot ``Message`` obyektidan soʻrov yasaydi."""
    replied = getattr(message, "reply_to_message", None)
    replied_text = (getattr(replied, "text", None) or getattr(replied, "caption", None) or "") if replied else ""
    user = getattr(message, "from_user", None)
    return ReminderRequest(
        chat_id=message.chat.id,
        thread_id=getattr(message, "message_thread_id", None),
        message_id=message.message_id,
        user_id=getattr(user, "id", 0) or 0,
        user_name=user_name,
        text=text,
        replied_text=replied_text,
    )
