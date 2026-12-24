"""Sotuvchilar uchun avtomatik eslatmalar (follow-up reminders).

Sotuvchi Oishaga yozganda (reply yoki @mention) xabar LLM orqali tahlil qilinadi:
 - aniq soʻrov ("ertalab 9 da eslat") -> shu vaqtga eslatma;
 - vaʼda/kelishuv ("ertaga 10 da aloqaga chiqish kerak") -> Oisha oʻzi
   15 daqiqa oldin eslatadi va lid boʻlsa AmoCRM vazifa qoʻyadi.

Eslatmalar DB (``sales_reminders``) da turadi, ``sales_reminder_loop`` har
daqiqada muddati kelganlarini oʻsha chat/topicga, asl xabarga reply qilib yuboradi.
Oʻchirish: ``SALES_REMINDERS=0``.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from src.time_utils import get_local_now, get_local_timezone

logger = logging.getLogger("SalesReminders")

LEAD_ID_RE = re.compile(r"(?:#|leads/detail/)(\d{6,10})")
MAX_AHEAD_DAYS = 60
MAX_ATTEMPTS = 5
RETRY_SECONDS = 120
_TABLE_READY = False
_due = asyncio.Event()

_CREATE_SQL = (
    "CREATE TABLE IF NOT EXISTS sales_reminders ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "chat_id INTEGER NOT NULL, thread_id INTEGER, reply_to_msg_id INTEGER, "
    "user_id INTEGER, user_name TEXT, lead_id INTEGER, "
    "remind_at INTEGER NOT NULL, text TEXT NOT NULL, "
    "status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, "
    "inferred INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)"
)

_SYSTEM = (
    "Sen sotuv boʻlimi yordamchisisan. Sotuvchining xabaridan eslatma va "
    "kelishilgan aloqa vaqtlarini ajratib olasan. Faqat JSON qaytar."
)

_PROMPT = """Hozir: {now} (Asia/Tashkent, {weekday}).
Sotuvchi: {user}
Sotuvchi javob bergan xabar (lid kartasi boʻlishi mumkin):
<<<{replied}>>>
Sotuvchi xabari:
<<<{message}>>>

Vazifa: eslatma kerakmi, aniqla.
Qoidalar:
1. Aniq eslatma soʻralsa ("eslat", "eslatma ber", "esimga sol") - aynan oʻsha vaqt.
2. Mijoz bilan aloqa/uchrashuv/qoʻngʻiroq uchun ANIQ vaqt (soat) aytilsa
   (eslatma soʻralmasa ham) - oʻsha vaqtdan 15 daqiqa oldin eslatma qoʻsh va
   call_at ga aytilgan vaqtni yoz.
3. Vaqt noaniq boʻlsa ("ertaga", "keyinroq", "hafta boshida") - ish vaqti
   ichida eslatish vaqtini tanla (masalan ertaga 09:30), inferred=true qil,
   call_at=null qoldir. Aniq aytilmagan vaqtni hech qachon call_at ga yozma.
4. Hech qanday vaʼda yoki vaqt boʻlmasa - boʻsh roʻyxat.
5. text - sotuvchiga qisqa, aniq oʻzbekcha eslatma (mijoz ismi, nima qilish kerak).

Format (faqat JSON):
{{"reminders": [{{"remind_at": "YYYY-MM-DD HH:MM", "call_at": "YYYY-MM-DD HH:MM yoki null", "inferred": false, "text": "..."}}]}}"""

_WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]


@dataclass
class Reminder:
    remind_at: datetime
    text: str
    call_at: Optional[datetime] = None
    inferred: bool = False


def extract_lead_id(*texts: Optional[str]) -> Optional[int]:
    for t in texts:
        m = LEAD_ID_RE.search(t or "")
        if m:
            return int(m.group(1))
    return None


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.strptime(value.strip()[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return dt.replace(tzinfo=get_local_timezone())


def parse_llm_reminders(raw: str, now: datetime) -> list[Reminder]:
    """LLM javobini tekshirib, toʻgʻri eslatmalarga aylantiradi."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return []
    out: list[Reminder] = []
    for item in (data.get("reminders") or [])[:3]:
        if not isinstance(item, dict):
            continue
        at = _parse_dt(item.get("remind_at"))
        text = str(item.get("text") or "").strip()
        if not at or not text:
            continue
        inferred = bool(item.get("inferred"))
        call_at = None if inferred else _parse_dt(item.get("call_at"))
        if call_at and (call_at <= now or call_at > now + timedelta(days=MAX_AHEAD_DAYS)):
            call_at = None
        if at > now + timedelta(days=MAX_AHEAD_DAYS):
            continue
        if at <= now - timedelta(minutes=1):
            if not call_at:
                continue
            at = now  # aloqa hali oldinda: kech qolgan eslatma darhol yuboriladi
        out.append(Reminder(at, text[:500], call_at, inferred))
    return out


async def _ensure_table(db) -> None:
    global _TABLE_READY
    if not _TABLE_READY:
        await db.execute(_CREATE_SQL)
        _TABLE_READY = True


async def extract_reminders(message: str, replied: str, user_name: str,
                            now: Optional[datetime] = None) -> list[Reminder]:
    from src.services.utils.free_ai_router import get_free_ai_router

    now = now or get_local_now()
    prompt = _PROMPT.format(
        now=now.strftime("%Y-%m-%d %H:%M"), weekday=_WEEKDAYS[now.weekday()],
        user=user_name or "-", replied=(replied or "-")[:1500], message=message[:1500],
    )
    result = await get_free_ai_router().generate_text(
        prompt, system=_SYSTEM, max_tokens=400, temperature=0.1, timeout_seconds=40,
    )
    return parse_llm_reminders(getattr(result, "text", "") or "", now)


async def _create_crm_task(lead_id: int, due_at: datetime, text: str) -> tuple[bool, str]:
    """AmoCRM lidiga vazifa qoʻyadi. Natija: (muvaffaqiyat, sabab)."""
    try:
        from src.context import app_ctx

        controller = getattr(app_ctx, "msg_controller", None)
        amo = getattr(getattr(controller, "crm", None), "amocrm", None) or getattr(app_ctx, "amocrm", None)
        if amo is None:
            return False, "amocrm_unavailable"
        ok = await amo.create_task(lead_id, f"🤖 {text}", int(due_at.timestamp()))
        if ok is False:
            return False, str(getattr(amo, "last_error", "") or "create_task_failed")
        return True, ""
    except Exception:
        logger.warning("[REMINDER] amoCRM vazifa yaratilmadi lead=%s", lead_id, exc_info=True)
        return False, "exception"


async def save_reminders(*, chat_id: int, thread_id: Optional[int], message_id: int,
                         user_id: int, user_name: str, lead_id: Optional[int],
                         reminders: list[Reminder]) -> int:
    """Eslatmalarni ``sales_reminders`` jadvaliga yozadi, yozilganlar sonini qaytaradi."""
    from src.database_pool import db_pool

    await _ensure_table(db_pool)
    for r in reminders:
        await db_pool.execute(
            "INSERT INTO sales_reminders (chat_id, thread_id, reply_to_msg_id, user_id, "
            "user_name, lead_id, remind_at, text, status, inferred, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            [chat_id, thread_id, message_id, user_id, user_name, lead_id,
             int(r.remind_at.timestamp()), r.text, int(r.inferred), int(time.time())],
        )
    await db_pool.commit()
    loop = asyncio.get_running_loop()
    for reminder in reminders:
        delay = reminder.remind_at.timestamp() - time.time()
        if delay <= 120:
            loop.call_later(max(0, delay), _due.set)
    return len(reminders)


async def capture_from_message(*, chat_id: int, thread_id: Optional[int], message_id: int,
                               user_id: int, user_name: str, text: str,
                               replied_text: str = "") -> list[Reminder]:
    """Xabardan eslatmalarni ajratib DB ga yozadi. Xato boʻlsa jim qaytadi."""
    if os.getenv("SALES_REMINDERS", "1") != "1" or not (text or "").strip():
        return []
    try:
        reminders = await extract_reminders(text, replied_text, user_name)
        if not reminders:
            return []
        lead_id = extract_lead_id(replied_text, text)
        await save_reminders(chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                             user_id=user_id, user_name=user_name, lead_id=lead_id,
                             reminders=reminders)
        for r in reminders:
            if lead_id and r.call_at:
                await _create_crm_task(lead_id, r.call_at, r.text)
        logger.info("[REMINDER] %s ta eslatma saqlandi chat=%s lead=%s", len(reminders), chat_id, lead_id)
        return reminders
    except Exception:
        logger.warning("[REMINDER] capture xatosi", exc_info=True)
        return []


def format_reminder(row: dict) -> str:
    name = html.escape(str(row.get("user_name") or "Hamkasb"))
    mention = f'<a href="tg://user?id={row["user_id"]}">{name}</a>' if row.get("user_id") else name
    head = "eslatma (vaqtni men tanladim, aniq kelishilmagan)" if row.get("inferred") else "eslatma"
    lines = [f"⏰ {mention}, {head}:", html.escape(str(row.get("text") or ""))]
    if row.get("lead_id"):
        lid = row["lead_id"]
        lines.append(f'🧾 <a href="https://jonbranding.amocrm.ru/leads/detail/{lid}">AmoCRM #{lid}</a>')
    return "\n".join(lines)


def _post(token: str, payload: dict) -> int:
    import requests

    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=20)
        return r.status_code
    except requests.RequestException:
        return 0


def build_payload(row: dict, *, with_thread: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": row["chat_id"], "text": format_reminder(row),
        "parse_mode": "HTML", "disable_web_page_preview": True,
    }
    if with_thread and row.get("thread_id"):
        payload["message_thread_id"] = row["thread_id"]
    if with_thread and row.get("reply_to_msg_id"):
        payload["reply_parameters"] = {"message_id": row["reply_to_msg_id"],
                                       "allow_sending_without_reply": True}
    return payload


def _send(token: str, row: dict, post=None) -> bool:
    """Eslatmani yuboradi. Topic yoki reply sababli rad etilsa, oddiy xabar qilib qayta yuboradi."""
    post = post or _post
    status = post(token, build_payload(row))
    if status == 200:
        return True
    if status == 400 and (row.get("thread_id") or row.get("reply_to_msg_id")):
        logger.warning("[REMINDER] id=%s topic/reply rad etildi, oddiy xabar yuborilmoqda", row.get("id"))
        return post(token, build_payload(row, with_thread=False)) == 200
    logger.warning("[REMINDER] id=%s yuborilmadi, HTTP %s", row.get("id"), status)
    return False


def next_state_sql(row: dict, ok: bool, now_ts: int) -> tuple[str, list]:
    """Yuborish natijasiga koʻra keyingi holat: vaqtinchalik xatoda qayta urinadi."""
    if ok:
        return "UPDATE sales_reminders SET status = 'sent' WHERE id = ?", [row["id"]]
    attempts = int(row.get("attempts") or 0) + 1
    if attempts >= MAX_ATTEMPTS:
        return ("UPDATE sales_reminders SET status = 'failed', attempts = ? WHERE id = ?",
                [attempts, row["id"]])
    return ("UPDATE sales_reminders SET attempts = ?, remind_at = ? WHERE id = ?",
            [attempts, now_ts + RETRY_SECONDS * attempts, row["id"]])


async def sales_reminder_loop() -> None:
    from src.database_pool import db_pool
    from src.settings import settings

    if os.getenv("SALES_REMINDERS", "1") != "1":
        return
    token = settings.BOT_TOKEN.get_secret_value()
    while True:
        try:
            await _ensure_table(db_pool)
            rows = await db_pool.execute(
                "SELECT id, chat_id, thread_id, reply_to_msg_id, user_id, user_name, lead_id, text, attempts, inferred "
                "FROM sales_reminders WHERE status = 'pending' AND remind_at <= ? "
                "ORDER BY remind_at LIMIT 20",
                [int(time.time())],
            )
            cols = ["id", "chat_id", "thread_id", "reply_to_msg_id", "user_id", "user_name",
                    "lead_id", "text", "attempts", "inferred"]
            for row in rows:
                data = {c: row[i] for i, c in enumerate(cols)}
                still = await db_pool.execute("SELECT status FROM sales_reminders WHERE id = ?", [data["id"]])
                if not still or still[0][0] != "pending":
                    continue  # foydalanuvchi shu orada bekor qildi
                ok = await asyncio.to_thread(_send, token, data)
                await db_pool.execute(*next_state_sql(data, ok, int(time.time())))
                await db_pool.commit()
        except Exception as e:
            logger.error("[REMINDER] loop xatosi: %s", e)
        try:
            await asyncio.wait_for(_due.wait(), timeout=60)
        except TimeoutError:
            pass
        _due.clear()
