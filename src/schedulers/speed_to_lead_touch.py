"""Speed-to-lead: "lidga javob berildi" ni faqat haqiqiy aloqa boʻyicha aniqlash.

Egasi qoidasi (2026-12-11): javob = ulangan qoʻngʻiroq (davomiyligi > 0) yoki mijozga
odam yuborgan xabar. Bosqich oʻzgarishi, teg, izoh yoki ulanmagan qoʻngʻiroq javob emas.
Qoʻngʻiroq yozuvi telefoniyaga qarab lidga yoki kontaktga tushadi — ikkalasi ham koʻriladi.

Masʼul: avval lidning "Sotuvchi" maydoni, keyin sotuvchi tegi, keyin masʼul user
(umumiy "Sotuv boʻlimi" akkauntidan tashqari). Ism va Telegram — asosiy jamoa roʻyxatidan.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import time
from typing import Any, Dict, Iterable, List, Optional

CHAT_EVENT = "outgoing_chat_message"
CALL_NOTE_TYPES = ("call_out", "call_in")


def human_chat_ts(events: Iterable[Dict[str, Any]], created: int) -> Optional[int]:
    times = [int(e["created_at"]) for e in events
             if e.get("type") == CHAT_EVENT and int(e.get("created_by") or 0) != 0
             and int(e.get("created_at") or 0) >= created]
    return min(times) if times else None


def connected_call_ts(notes: Iterable[Dict[str, Any]], created: int) -> Optional[int]:
    times = []
    for n in notes:
        params = n.get("params") or {}
        try:
            duration = int(params.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        if n.get("note_type") in CALL_NOTE_TYPES and duration > 0 and int(n.get("created_at") or 0) >= created:
            times.append(int(n["created_at"]))
    return min(times) if times else None


def waiting_since(lead_id: int, created: int, now: float) -> int:
    """Sotuvchi kutilayotgan payt. Instagramda suhbatni Oisha olib borayotgan boʻlsa, hozir: eslatma kerak emas."""
    from src.services.core.instagram import crm_inbox, dm_policy

    if not dm_policy.crm_reply_mode():
        return created
    try:
        return max(created, int(crm_inbox.seller_clock(lead_id, now) or created))
    except Exception as exc:  # noqa: BLE001 - baza jim boʻlsa ham eslatma yoʻqolmasin
        logging.getLogger(__name__).warning("[SPEED-TO-LEAD] Oisha suhbati oʻqilmadi: %s", type(exc).__name__)
        return created


def format_duration(minutes: float) -> str:
    """205 -> "3 soat 25 daqiqa", 1505 -> "1 kun 1 soat 5 daqiqa"; nol birliklar tushib qoladi."""
    total = int(minutes)
    if total < 1:
        return "1 daqiqadan kam"
    days, rest = divmod(total, 1440)
    hours, mins = divmod(rest, 60)
    parts = [f"{v} {u}" for v, u in ((days, "kun"), (hours, "soat"), (mins, "daqiqa")) if v]
    return " ".join(parts)


def clean_title(name: Any, lead_id: Any) -> str:
    """Lid nomidagi ortiqcha ajratuvchilarni ("Одил |") tozalab, HTML escape qiladi."""
    text = str(name or "").strip().strip("|-–—,;:/ ").strip()
    return html.escape(text or f"Lid #{lead_id}")


def _seller_field_value(lead: Dict[str, Any]) -> str:
    try:
        from src.services.core.crm.seller_field import SELLER_FIELD_ID
    except ImportError:  # API qatlami yoʻq muhit — teg boʻyicha aniqlanadi
        return ""
    for field in lead.get("custom_fields_values") or []:
        if field.get("field_id") == SELLER_FIELD_ID:
            for value in field.get("values") or []:
                if value.get("value"):
                    return str(value["value"])
    return ""


def lead_seller(lead: Dict[str, Any]) -> Optional[Any]:
    """Lidning sotuvchisi (team_roster StaffMember) yoki None."""
    from src.services.core.crm.team_roster import find_staff, get_lead_assigned_seller

    field_value = _seller_field_value(lead)
    by_field = find_staff(field_value) if field_value else None
    if by_field:
        return by_field
    return get_lead_assigned_seller(lead)


def staff_mention(staff: Any) -> str:
    from src.services.core.crm.staff_address import address_name_of

    name = html.escape(address_name_of(staff, staff.slug))
    return f'<a href="tg://user?id={int(staff.tg_user_id)}">{name}</a>' if staff.tg_user_id else f"<b>{name}</b>"


async def fetch_call_notes(amocrm: Any, lead: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Lid va uning kontaktlaridagi (3 tagacha) qoʻngʻiroq yozuvlari."""
    targets = [("leads", int(lead["id"]))]
    for contact in ((lead.get("_embedded") or {}).get("contacts") or [])[:3]:
        if contact.get("id"):
            targets.append(("contacts", int(contact["id"])))
    notes: List[Dict[str, Any]] = []
    for entity_type, entity_id in targets:
        notes += await amocrm.get_notes(
            entity_type, entity_id=entity_id, note_types=list(CALL_NOTE_TYPES), limit=100
        ) or []
    return notes


async def first_touch(amocrm: Any, lead: dict, created: int) -> tuple[Optional[int], list]:
    from src.services.core.marketing.attribution_sync import _fetch_lead_events

    events = await _fetch_lead_events(amocrm, int(lead["id"]))
    notes = await fetch_call_notes(amocrm, lead)
    chats = [(ts, e) for e in events if (ts := human_chat_ts([e], created))]
    calls = [(ts, n) for n in notes if (ts := connected_call_ts([n], created))]
    earliest = min((ts for ts, _ in chats + calls), default=None)
    return earliest, [row for ts, row in chats + calls if ts == earliest]


def _call_history(stamp: int) -> list:
    from src.services.call_analytics.moizvonki_calls import fetch_calls

    email, key = os.getenv("MOIZVONKI_EMAIL"), os.getenv("MOIZVONKI_API_KEY")
    if not email or not key:
        return []
    return fetch_calls(email, key, stamp - 60, stamp + 60, os.getenv("MOIZVONKI_DOMAIN", ""),
                       deadline=time.monotonic() + 8)


def call_staff(note: dict) -> Optional[Any]:
    from src.services.core.crm.team_roster import get_active_staff

    params = note["params"]
    if params.get("source") != "moizvonkiru" or not params.get("uniq"):
        return None
    stamp = int(note["created_at"])
    accounts = {
        str(c.get("user_account") or "").strip().lower() for c in _call_history(stamp)
        if str(c.get("db_call_id")) == str(params["uniq"])
        and str(c.get("start_time")) == str(stamp)
        and str(c.get("duration")) == str(params["duration"])
        and str(c.get("answered")).lower() in {"1", "true"}
    }
    if len(accounts) != 1 or "" in accounts:
        return None
    matches = [m for m in get_active_staff(include_owner=True)
               if accounts.intersection(email.lower() for email in m.moizvonki_emails)]
    return matches[0] if len(matches) == 1 else None


async def responder(rows: list, shared_id: int, seller_map: dict) -> str:
    from src.services.core.crm.team_roster import get_active_staff

    mentions = set()
    try:
        for row in rows:
            if row.get("type") == CHAT_EVENT:
                uid = int(row["created_by"])
                if uid == shared_id:
                    return ""
                matches = [m for m in get_active_staff(include_owner=True) if m.amocrm_user_id == uid]
                if not matches and seller_map.get(uid):
                    mentions.add(f'<a href="tg://user?id={seller_map[uid]}">Menejer</a>')
                    continue
                staff = matches[0] if len(matches) == 1 else None
            else:
                staff = await asyncio.to_thread(call_staff, row)
            if not staff:
                return ""
            mentions.add(staff_mention(staff))
    except Exception as exc:
        logging.getLogger(__name__).warning("Responder lookup: %s", type(exc).__name__)
        return ""
    return mentions.pop() if len(mentions) == 1 else ""
