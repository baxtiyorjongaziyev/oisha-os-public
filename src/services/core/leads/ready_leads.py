"""Tayyor lid (telefoni bor): guruhga «Kim oladi?» kartasi va qoʻngʻiroq nazorati.

Owner qoidasi (2026-12-05):
- Guruhga faqat tayyor lid chiqadi, sotuvchi uni oʻzi oladi.
- Ishxonada boʻlmagan odam ololmaydi (davomat: bugun keldi, ketmagan, hozir tashqarida emas).
- Olgan odam darhol qoʻngʻiroq qiladi. Moizvonki tasdiqlamasa, lid olinmagan hisoblanadi
  va qayta eʼlon qilinadi. amoCRM da masʼul faqat tasdiqdan keyin yoziladi.

Holatlar: open -> claimed -> called; qoʻngʻiroq boʻlmasa claimed -> open.
Raqam lid olinmaguncha yashirin. Kartani faqat ready_leads_loop yuboradi.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import time
from typing import Any, Optional

import requests

from src.settings import settings
from src.time_utils import get_local_now, is_quiet_hours

logger = logging.getLogger("ReadyLeads")

CALL_WITHIN_SEC = 5 * 60
VERIFY_AFTER_SEC = 10 * 60  # telefon ilovasi qoʻngʻiroqni Moizvonkiga kechroq yuklashi mumkin
_CLOCK_SKEW_SEC = 60
_LATE_PROOF_SEC = 2 * 3600  # uzun suhbat faqat tugagach koʻrinadi
_INTERVAL_SEC = 20
_CALLS_EVERY_SEC = 60
TAKE_PREFIX = "readylead:"
_PHONE_LIKE = re.compile(r"\+?\d(?:[\s\-()]*\d){6,}")

_SCHEMA = """CREATE TABLE IF NOT EXISTS ready_leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    details TEXT NOT NULL,
    amo_id INTEGER,
    state TEXT NOT NULL DEFAULT 'open',
    staff_slug TEXT,
    claimed_at INTEGER,
    message_id INTEGER,
    created_at INTEGER NOT NULL,
    UNIQUE (phone))"""


async def _sql(pool: Any, query: str, params: Optional[list] = None) -> list:
    rows = await pool.execute(query, params or [])
    await pool.commit()
    return rows or []


async def add_ready_lead(pool: Any, *, client_id: str, name: str, phone: str, details: str,
                         amo_id: Optional[int]) -> bool:
    """False: shu raqam oldin qoʻshilgan (bitta bitimni ikki sotuvchi olmasin)."""
    await _sql(pool, _SCHEMA)
    rows = await _sql(
        pool,
        """INSERT INTO ready_leads (client_id, name, phone, details, amo_id, created_at)
        VALUES (?,?,?,?,?,?) ON CONFLICT(phone) DO NOTHING RETURNING id""",
        [client_id, name, phone, _PHONE_LIKE.sub("•••", details)[:900], amo_id, int(time.time())],
    )
    return bool(rows)


def _card(row: Any, status: str, show_phone: bool) -> str:
    phone = str(row["phone"])
    amo = f"amoCRM: #{row['amo_id']}" if row["amo_id"] else "amoCRM holati tasdiqlanmadi. Avval mavjud murojaatni tekshiring."
    return (
        f"{status}\n\n"
        f"👤 {html.escape(str(row['name']))}\n"
        f"📞 {html.escape(phone if show_phone else phone[:6] + ' ••• •• ' + phone[-2:])}\n"
        f"💬 {html.escape(str(row['details']))}\n"
        f"🧾 {amo}"
    )


def _bot_api(method: str, payload: dict) -> Optional[dict]:
    token = settings.BOT_TOKEN.get_secret_value() if settings.BOT_TOKEN else ""
    if not token or not payload.get("chat_id", settings.NEW_LEAD_GROUP_ID):
        return None
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json={"chat_id": settings.NEW_LEAD_GROUP_ID, "parse_mode": "HTML", **payload}, timeout=10,
        )
        if resp.status_code == 200:
            return resp.json().get("result") or {}
        logger.error("[READY-LEAD] Telegram %s: HTTP %s", method, resp.status_code)
        if method == "sendMessage" and resp.status_code in (400, 403, 429) and "chat_id" in payload:
            return {"rejected": True}
    except (requests.RequestException, ValueError) as exc:
        logger.error("[READY-LEAD] Telegram %s: %s", method, type(exc).__name__)
    return None


async def _edit(row: Any, status: str, show_phone: bool) -> None:
    if row["message_id"]:
        await asyncio.to_thread(_bot_api, "editMessageText", {
            "message_id": int(row["message_id"]), "text": _card(row, status, show_phone)})


async def _announce(pool: Any) -> None:
    rows = await _sql(pool, "SELECT * FROM ready_leads WHERE state='open' AND message_id IS NULL ORDER BY id LIMIT 10")
    for row in rows:
        again = " (qaytgan lid)" if row["claimed_at"] else ""
        payload = {
            "text": _card(row, (
                f"🔥 <b>Tayyor lid{again}. Kim oladi?</b>\n"
                "Faqat ishxonadagi sotuvchi oladi. Olgach 5 daqiqa ichida qoʻngʻiroq qiling: "
                "Moizvonkida qoʻngʻiroq boʻlmasa, lid qaytadi."), False),
            "reply_markup": {"inline_keyboard": [[
                {"text": "🙋 Men olaman", "callback_data": f"{TAKE_PREFIX}{row['id']}"}]]},
        }
        if settings.NEW_LEAD_TOPIC_ID not in (None, 1):
            payload["message_thread_id"] = settings.NEW_LEAD_TOPIC_ID
        sent = await asyncio.to_thread(_bot_api, "sendMessage", payload)
        if sent and sent.get("message_id"):
            await _sql(pool, "UPDATE ready_leads SET message_id=? WHERE id=?", [int(sent["message_id"]), row["id"]])


async def in_office(pool: Any, telegram_id: int) -> bool:
    """Bugun kelgan, ketmagan va jonli lokatsiya boʻyicha hozir tashqarida emas."""
    from src.services.core.attendance import auto_presence
    from src.services.core.leads.assignment import LeadAssigner

    duty = [p for p in await LeadAssigner(None, pool).on_duty() if str(p.get("telegram_id")) == str(telegram_id)]
    if not duty:
        return False
    await auto_presence.init_tables(pool)
    rows = await _sql(pool, "SELECT inside, last_seen FROM attendance_auto_state WHERE employee_id=?",
                      [int(duty[0]["employee_id"])])
    midnight = get_local_now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return not (rows and int(rows[0]["last_seen"]) >= midnight and not int(rows[0]["inside"]))


async def take(pool: Any, lead_id: int, telegram_id: int) -> str:
    """«Men olaman» bosildi. Bosgan odamga koʻrsatiladigan matn."""
    from src.services.core.crm.team_roster import find_staff

    staff = find_staff(telegram_id)
    # Rahbar (admin) ham oladi: oqimni oʻzi sinab koʻrishi uchun. Moizvonki akkaunti shart.
    if staff is None or staff.role not in ("seller", "admin") or not staff.moizvonki_emails:
        return "Lidni faqat sotuvchi olishi mumkin."
    if not await in_office(pool, telegram_id):
        return "Ishxonada emassiz, lidni ololmaysiz. Avval botda «Keldim» belgisini qoʻying (/keldim)."
    from src.services.core.leads.seller_availability import refusal

    reason = await refusal(pool, staff.slug, telegram_id, lead_id, get_local_now())
    if reason:
        return reason
    rows = await _sql(
        pool,
        """UPDATE ready_leads SET state='claimed', staff_slug=?, claimed_at=?
        WHERE id=? AND state='open' RETURNING *""",
        [staff.slug, int(time.time()), lead_id],
    )
    if not rows:
        return "Bu lid allaqachon olingan."
    await _edit(rows[0], f"📞 <b>{html.escape(staff.name)}</b> oldi. 5 daqiqa ichida qoʻngʻiroq qilishi kerak.", True)
    return f"Hozir qoʻngʻiroq qiling: {rows[0]['phone']}. 5 daqiqa vaqtingiz bor."


def _fetch_calls(since: int) -> Optional[list[dict]]:
    """None: Moizvonki javob bermadi, hech kimning lidi qaytarilmaydi."""
    from src.services.call_analytics.moizvonki_calls import fetch_calls

    email, key = os.getenv("MOIZVONKI_EMAIL", ""), os.getenv("MOIZVONKI_API_KEY", "")
    if not email or not key:
        logger.error("[READY-LEAD] Moizvonki sozlanmagan, qoʻngʻiroq tekshirilmadi")
        return None
    try:
        return fetch_calls(email, key, since, int(time.time()), os.getenv("MOIZVONKI_DOMAIN", ""),
                           deadline=time.monotonic() + 60)
    except Exception as exc:  # noqa: BLE001 - xato matnida kalit boʻlishi mumkin
        logger.error("[READY-LEAD] Moizvonki: %s", type(exc).__name__)
        return None


def called_in_time(calls: list[dict], phone: str, accounts: tuple[str, ...], claimed_at: int) -> bool:
    """Shu sotuvchi shu raqamga olganidan keyin 5 daqiqa ichida chiquvchi qoʻngʻiroq qilganmi."""
    def tail(value: Any) -> str:
        return re.sub(r"\D", "", str(value or ""))[-9:]

    emails = {a.lower() for a in accounts}
    return any(
        str(c.get("direction")) == "1"
        and str(c.get("user_account") or "").lower() in emails
        and tail(c.get("client_number")) == tail(phone)
        and claimed_at - _CLOCK_SKEW_SEC <= int(c.get("start_time") or 0)
        <= claimed_at + CALL_WITHIN_SEC + _CLOCK_SKEW_SEC
        for c in calls
    )


async def _save_owner(row: Any, staff_name: str) -> bool:
    from src.handlers.group_lead_crm import _apply_exclusive_seller_ownership
    from src.schedulers.hunter_retry_scheduler import _amocrm

    try:
        amocrm = _amocrm()
        lead = await amocrm.get_lead(int(row["amo_id"]))
        if not lead:  # bitim oʻqilmasa yozilmaydi: mavjud teglar oʻchib ketadi
            return False
        return await _apply_exclusive_seller_ownership(
            amocrm, int(row["amo_id"]), staff_name, f"Instagram: {row['name']}", initial_lead=lead)
    except Exception as exc:  # noqa: BLE001
        logger.error("[READY-LEAD] amoCRM masʼul yozilmadi: %s", type(exc).__name__)
        return False


async def check_calls(pool: Any) -> None:
    from src.services.core.crm.team_roster import find_staff

    now = int(time.time())
    rows = await _sql(
        pool,
        """SELECT * FROM ready_leads WHERE state='claimed'
        OR (state='open' AND claimed_at > ?) ORDER BY id""",
        [now - _LATE_PROOF_SEC],
    )
    if not rows:
        return
    calls = await asyncio.to_thread(_fetch_calls, min(int(r["claimed_at"]) for r in rows) - _CLOCK_SKEW_SEC)
    if calls is None:
        return
    for row in rows:
        staff = find_staff(row["staff_slug"])
        name = staff.name if staff else str(row["staff_slug"])
        claimed_at = int(row["claimed_at"])
        # claimed_at sharti: orada boshqa sotuvchi olgan boʻlsa, uning haqi buzilmaydi
        where, key = "WHERE id=? AND state=? AND claimed_at=? RETURNING id", [row["id"], row["state"], claimed_at]
        if staff and called_in_time(calls, row["phone"], staff.moizvonki_emails, claimed_at):
            if await _sql(pool, f"UPDATE ready_leads SET state='called' {where}", key):  # nosec B608
                status = f"✅ Lid <b>{html.escape(name)}</b>da. Qoʻngʻiroq Moizvonkida tasdiqlandi."
                if row["amo_id"] and not await _save_owner(row, name.split()[0]):
                    status += "\n⚠️ amoCRM da masʼul yozilmadi, qoʻlda belgilang."
                await _edit(row, status, True)
        elif row["state"] == "claimed" and now - claimed_at >= VERIFY_AFTER_SEC:
            if await _sql(pool, f"UPDATE ready_leads SET state='open', message_id=NULL {where}", key):  # nosec B608
                await _edit(row, f"↩️ <b>{html.escape(name)}</b> qoʻngʻiroq qilmadi, lid olinmagan hisoblanadi.", False)


async def ready_leads_loop() -> None:
    from src.database_pool import db_pool

    await asyncio.sleep(30)
    next_calls = 0.0
    while True:
        try:
            await _sql(db_pool, _SCHEMA)
            if time.monotonic() >= next_calls:
                next_calls = time.monotonic() + _CALLS_EVERY_SEC
                await check_calls(db_pool)
            if not is_quiet_hours(get_local_now()):  # tekshiruv tunda ham yuradi, yangi xabar yoʻq
                await _announce(db_pool)
        except Exception as exc:  # noqa: BLE001
            logger.error("[READY-LEAD] Sikl xatosi: %s", type(exc).__name__)
        await asyncio.sleep(_INTERVAL_SEC)
