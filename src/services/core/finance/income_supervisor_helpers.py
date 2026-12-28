"""Stateless helpers, Telegram Bot API dispatch, and message formatters for income_supervisor."""
from __future__ import annotations

import html
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

import requests

from src.private_identity import private_int, real_id, real_text
from src.services.core.finance import team_directory
from src.settings import settings

logger = logging.getLogger("OishaIncomeSupervisor")

# AmoCRM responsible_user_id -> Airtable 'Jamoa' record ID.
# <private id> = "Sotuv boʻlimi" umumiy akkaunti: unda hamma sotuvchi ishlaydi, u bitta odam emas.
# Shuning uchun u yerda yoʻq — tegsiz lid sotuvchisi taxmin qilinmaydi, menejerlarning oʻzidan soʻraladi.
AMOCRM_USER_TO_JAMOA: Dict[int, str] = {
    private_int("staff.baxtiyorjon.amocrm_id"): "reccXjZIGIcRezKgB",   # Baxtiyorjon Gaziyev
}

# Sotuvchi ismi va Telegrami kodda saqlanmaydi — Airtable "Jamoa" jadvalidan
# (team_directory). Quyidagi taxalluslar faqat Izoh matnidagi qisqa ismlar uchun.
NAME_TO_JAMOA: Dict[str, str] = {
    real_text("tetamura"): "rec8fmSHRpZi5Rx9N",
    real_text("tetanura"): "rec8fmSHRpZi5Rx9N",
    "baxtiyorjon": "reccXjZIGIcRezKgB",
    "baxtiyor": "reccXjZIGIcRezKgB",
    real_text("alfatoybek"): "recp8ClrBsXi6G0Km",
    real_text("alfatoy"): "recp8ClrBsXi6G0Km",
    real_text("kappanboy"): "recPi9SROzJNK8SX7",
}

# Strict boundary: All finance tracking and seller attribution starts from September 2026
SEPTEMBER_START_DATE: str = "2026-09-01"
REMIND_AFTER_SECONDS = 24 * 3600
WORK_HOURS = (10, 19)  # eslatma faqat ofis vaqtida (Toshkent)
_ASK_EXCLUDED_ROLES = {"Ceo"}  # egasi soʻralmaydi — menejerlarning oʻzidan soʻraladi


def ask_targets(team: Dict[str, Dict[str, str]]) -> List[str]:
    """Soʻraladigan menejerlar: Jamoa jadvalidagi sotuv roli va haqiqiy Telegrami borlar (egasi emas)."""
    handles = []
    for rid in team_directory.sellers(team):
        info = team[rid]
        if info.get("role") in _ASK_EXCLUDED_ROLES:
            continue
        handle = info.get("handle") or ""
        if handle and handle not in handles:
            handles.append(handle)
    return handles


def _sales_chat() -> tuple:
    sales_group_id = getattr(settings, "CRM_SALES_REPORT_GROUP_ID", None) or real_id(-1009000001001)
    sales_topic_id = getattr(settings, "CRM_SALES_REPORT_TOPIC_ID", None) or 115
    return int(sales_group_id), sales_topic_id


def _secret_text(value: Any) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value or "").strip()


def _send_tg_get_id(
    text: str,
    chat_id: int,
    topic_id: Optional[int] = None,
    reply_to: Optional[int] = None,
) -> Optional[int]:
    """Bot API orqali yuboradi va yuborilgan xabar ID sini qaytaradi (xatoda None)."""
    bot_token = _secret_text(getattr(settings, "BOT_TOKEN", None)) or os.getenv("BOT_TOKEN", "").strip()
    if not bot_token or not chat_id:
        return None
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if topic_id is not None:
        payload["message_thread_id"] = topic_id
    if reply_to:
        payload["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        res = requests.post(url, json=payload, timeout=10)
        if res.status_code != 200:
            return None
        return int(((res.json() or {}).get("result") or {}).get("message_id") or 0) or None
    except Exception as exc:
        logger.warning("[SUPERVISOR] Telegram dispatch failed: %s", exc)
        return None


def _send_tg_message(text: str, chat_id: int, topic_id: Optional[int] = None) -> bool:
    """Direct Telegram Bot API notification dispatch."""
    bot_token = _secret_text(getattr(settings, "BOT_TOKEN", None)) or os.getenv("BOT_TOKEN", "").strip()
    if not bot_token or not chat_id:
        return False

    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if topic_id is not None:
        payload["message_thread_id"] = topic_id

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        res = requests.post(url, json=payload, timeout=10)
        return res.status_code == 200
    except Exception as exc:
        logger.warning("[SUPERVISOR] Telegram dispatch failed: %s", exc)
        return False


def extract_phone_numbers(text: str) -> List[str]:
    """Extract 9-12 digit phone numbers from text."""
    if not text:
        return []
    cleaned = re.sub(r"[\s\-\(\)]+", "", text)
    matches = re.findall(r"(?:998)?\d{9}", cleaned)
    results = []
    for m in matches:
        digits = m if len(m) == 9 else m[-9:]
        results.append(digits)
    return list(set(results))


def extract_brand_or_client(text: str) -> List[str]:
    """Extract brand name or client name markers from note text."""
    if not text:
        return []
    queries = []
    brand_match = re.search(r"Brand(?:\s+nomi)?\s*[:\-]\s*([^\n\r,]+)", text, re.IGNORECASE)
    if brand_match:
        queries.append(brand_match.group(1).strip())
    client_match = re.search(r"Mijoz\s*[:\-]\s*([^\n\r,]+)", text, re.IGNORECASE)
    if client_match:
        queries.append(client_match.group(1).strip())
    return queries


def _lead_resolution(lead: Dict[str, Any], team: Dict[str, Dict[str, str]], label: str) -> Optional[Dict[str, Any]]:
    """Lid teglaridagi sotuvchi ("menejer:Sigmona") masʼul userdan ustun — sotuvchilar bitta
    amoCRM akkauntida ishlaydi. Teg bor-u, aniq bitta sotuvchiga olib bormasa — taxmin qilinmaydi."""
    from src.services.core.crm.lead_owner_resolver import _tag_names, owners_from_tags

    owners = owners_from_tags(_tag_names(lead))
    if owners:
        seller_id = team_directory.find_seller(team, owners[0]) if len(owners) == 1 else None
        source = f"AmoCRM teg ({label})"
    else:
        seller_id = AMOCRM_USER_TO_JAMOA.get(lead.get("responsible_user_id"))
        source = f"AmoCRM {label}"
    if not seller_id:
        return None
    return {"seller_id": seller_id, "source": source, "lead_id": lead.get("id"), "lead_name": lead.get("name")}


def _fetch_project_record(record_id: str) -> Optional[Dict[str, Any]]:
    """Fetch one Loyihalar record by ID via the shared Airtable client."""
    from src.services.core.airtable_sync import AirtableSync

    proj_sync = AirtableSync(table_name="Loyihalar")
    response = proj_sync._request("GET", f"{proj_sync.endpoint}/{record_id}")
    if response is None or response.status_code != 200:
        return None
    return response.json()


def _select_name(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    return (value or "").strip()


def _is_unassigned_income(record: Dict[str, Any]) -> bool:
    """Post-September, non-cancelled Kirim with no seller yet."""
    fields = record.get("fields", {}) or {}
    sana = str(fields.get("Sana") or "").strip()
    if sana and sana < SEPTEMBER_START_DATE:
        return False
    if _select_name(fields.get("Holat")) == "Bekor qilingan":
        return False
    return _select_name(fields.get("Turi")) == "Kirim" and not fields.get("Sotuvchi")


def _resolved_message(
    fields: Dict[str, Any],
    resolution: Dict[str, Any],
    team: Optional[Dict[str, Dict[str, str]]] = None,
) -> str:
    trx_title = fields.get("Tranzaksiya") or "Nomsiz kirim"
    summa = fields.get("Summa UZS") or fields.get("Summa") or 0
    valyuta = fields.get("Valyuta") or "UZS"
    izoh = (fields.get("Izoh") or "").strip()
    seller = team_directory.seller_label(team or {}, resolution["seller_id"])
    patent_extra = ""
    if "patent" in (trx_title + " " + izoh).lower() and summa > 5_000_000:
        patent_extra = " <i>(5 mln soʻmi xizmat haqi hisoblanadi, qolgani davlat boji)</i>"
    return (
        "🟢 <b>[OISHA AI NAZORATCHI] Kirim sotuvchisi aniqlandi:</b>\n\n"
        f"💰 <b>Summa:</b> {summa:,.0f} {valyuta}{patent_extra}\n"
        f"📝 <b>Tranzaksiya:</b> {trx_title}\n"
        f"👤 <b>Sotuvchi:</b> {seller}\n"
        f"🔍 <b>Manba:</b> {resolution['source']}"
    )


def _ask_line(team: Optional[Dict[str, Dict[str, str]]]) -> str:
    handles = ask_targets(team or {})
    who = " ".join(html.escape(h) for h in handles) if handles else "Sotuv menejerlari"
    return (
        real_text(
            f"❓ {who}, bu kirimni kim yopgan? Shu xabarga javob qilib sotuvchi ismini yozing "
            "(masalan: Sigmona) yoki oʻzingiz boʻlsangiz \"men\" deb yozing. "
            "Javobni Airtableʼga oʻzim yozib qoʻyaman."
        )
    )


def _unresolved_message(
    fields: Dict[str, Any], team: Optional[Dict[str, Dict[str, str]]] = None
) -> str:
    trx_title = html.escape(str(fields.get("Tranzaksiya") or "Nomsiz kirim"))
    summa = fields.get("Summa UZS") or fields.get("Summa") or 0
    valyuta = html.escape(str(fields.get("Valyuta") or "UZS"))
    izoh = (fields.get("Izoh") or "").strip()
    snippet = (izoh[:150] + ("..." if len(izoh) > 150 else "")) if izoh else "Izoh yoʻq"
    return (
        "⚠️ <b>[OISHA AI NAZORATCHI] Kirim boʻyicha sotuvchi aniqlanmadi</b>\n\n"
        f"💰 <b>Summa:</b> {summa:,.0f} {valyuta}\n"
        f"📝 <b>Tranzaksiya:</b> {trx_title}\n"
        f"📋 <b>Izoh:</b> <i>{html.escape(snippet)}</i>\n\n"
        f"{_ask_line(team)}"
    )


def _reminder_message(
    fields: Dict[str, Any], team: Optional[Dict[str, Dict[str, str]]] = None
) -> str:
    trx_title = html.escape(str(fields.get("Tranzaksiya") or "Nomsiz kirim"))
    return f"⏰ <b>Eslatma:</b> \"{trx_title}\" kirimi hali ham sotuvchisiz.\n{_ask_line(team)}"


def _in_work_hours(now: Optional[datetime] = None) -> bool:
    from src.time_utils import get_local_now

    cur = now or get_local_now()
    return WORK_HOURS[0] <= cur.hour < WORK_HOURS[1]
