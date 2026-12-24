"""Saytdagi "Sizga qo'ng'iroq qilamiz" so'rovi → AmoCRM lid + Telegram + vazifa.

OQIM:
    1. Telefon tekshiriladi va normallashtiriladi (+998XXXXXXXXX).
    2. AmoCRM'da aktiv bitim topiladi yoki ochiladi (`ensure_lead`);
       UTM / sahifa / referrer lid izohiga yoziladi — "qaysi reklama
       qo'ng'iroq olib keldi" savoliga javob shu yerdan.
    3. Sotuv guruhiga Telegram alert.
    4. Lidga "N daqiqada qo'ng'iroq qiling" vazifasi (default 5).

YOQISH: `CALLBACK_WIDGET_ENABLED=1` (default o'chiq).
QUIET HOURS: Telegram yo'q, vazifa ertalab 09:00 ga (missed_call_responder bilan bir xil).
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from html import escape
from typing import Any, Dict, Optional

from src.services.call_analytics.missed_call_responder import callback_deadline
from src.time_utils import get_local_now, is_quiet_hours

logger = logging.getLogger(__name__)

ENABLED_ENV = "CALLBACK_WIDGET_ENABLED"
SLA_ENV = "CALLBACK_REQUEST_SLA_MINUTES"
DEFAULT_SLA_MINUTES = 5

UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")
CLICK_ID_KEYS = ("fbclid", "gclid", "yclid")


class InvalidPhoneError(ValueError):
    """Telefon raqami noto'g'ri."""


def is_enabled() -> bool:
    return (os.getenv(ENABLED_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}


def intake_mode() -> str:
    """A site can collect callbacks in Oisha without enabling outbound forwarding."""
    if is_enabled():
        return "forward"
    if os.getenv("OISHA_CRM_CALLBACK_RECEIPTS") == "1":
        from src.services.core.crm.parallel import runtime
        if runtime.enabled():
            return "local"
    return "disabled"


def _sla_minutes() -> int:
    try:
        return max(1, int(os.getenv(SLA_ENV) or DEFAULT_SLA_MINUTES))
    except ValueError:
        return DEFAULT_SLA_MINUTES


def normalize_phone(raw: str) -> str:
    """O'zbekiston raqami → +998XXXXXXXXX; boshqa xalqaro raqam → +<raqamlar>."""
    from src.services.core.crm.parallel.duplicates import digits

    number = digits(raw)
    if number.startswith("00") and not raw.lstrip("(").strip().startswith("+"):
        number = number[2:]
    if not 10 <= len(number) <= 15 or number.startswith("0"):
        raise InvalidPhoneError("Telefon raqami notoʻgʻri")
    if number.startswith("998") and len(number) != 12:
        raise InvalidPhoneError("Oʻzbekiston raqami 12 raqamdan iborat boʻlishi kerak")
    return "+" + number


def source_label(tracking: Dict[str, str]) -> str:
    """Odam o'qiydigan manba: `instagram / cpc / kuzgi_aksiya` yoki `to'g'ridan-to'g'ri`."""
    if tracking.get("via") == "webmcp":
        rest = source_label({k: v for k, v in tracking.items() if k != "via"})
        return f"AI agent (WebMCP) · {rest}"
    parts = [tracking.get(k, "") for k in ("utm_source", "utm_medium", "utm_campaign")]
    parts = [p for p in parts if p]
    if parts:
        return " / ".join(parts)
    if tracking.get("gclid"):
        return "google (gclid)"
    if tracking.get("fbclid"):
        return "meta (fbclid)"
    referrer = tracking.get("referrer", "")
    return f"referrer: {referrer}" if referrer else "to'g'ridan-to'g'ri"


def build_note(name: str, phone: str, tracking: Dict[str, str]) -> str:
    lines = [
        "📲 Saytdan \"Sizga qo'ng'iroq qilamiz\" so'rovi",
        f"Ism: {name or '—'}",
        f"Telefon: {phone}",
        f"Manba: {source_label(tracking)}",
    ]
    for key in UTM_KEYS + CLICK_ID_KEYS:
        if tracking.get(key):
            lines.append(f"{key}: {tracking[key]}")
    for key, label in (("page_url", "Sahifa"), ("landing_url", "Kirish sahifasi"), ("referrer", "Referrer")):
        if tracking.get(key):
            lines.append(f"{label}: {tracking[key]}")
    return "\n".join(lines)


def build_alert(name: str, phone: str, tracking: Dict[str, str], lead_id: Optional[int], sla: int) -> str:
    lines = [
        "📲 <b>Saytdan qo'ng'iroq so'rovi!</b>",
        f"👤 {escape(name or 'Ism yozilmagan')}",
        f"📞 <code>{escape(phone)}</code>",
        f"🎯 Manba: {escape(source_label(tracking))}",
    ]
    if lead_id:
        lines.append(f"🔗 AmoCRM lid #{lead_id}")
    lines.append(f"⏱ <b>{sla} daqiqa ichida qo'ng'iroq qiling</b> — mijoz hozir issiq.")
    return "\n".join(lines)


def _get_amocrm() -> Any:
    from src.context import app_ctx
    amo = getattr(app_ctx, "amocrm_instance", None) or getattr(app_ctx, "amocrm", None)
    if amo is not None:
        return amo
    from src.services.core.crm.amocrm_sync import AmoCRMSync
    return AmoCRMSync()


async def _send_alert(text: str) -> bool:
    from src.services.core.instagram.leadgen_watchdog import send_admin_alert
    return bool(await asyncio.to_thread(send_admin_alert, text))


async def _callback_task(amocrm, lead_id, phone, now, sla):
    from src.services.core.crm.parallel.remote import AmoRemote
    due = callback_deadline(now, sla)
    text = f"📲 Saytdan qoʻngʻiroq soʻrovi ({phone}) — qoʻngʻiroq qiling"
    response = await amocrm.create_task(element_id=lead_id, text=text, complete_till=int(due.timestamp()))
    if not isinstance(response, dict):
        return False
    tasks = (response.get("_embedded") or {}).get("tasks")
    if not isinstance(tasks, list) or len(tasks) != 1 or not isinstance(tasks[0], dict):
        return False
    key = tasks[0].get("id")
    if type(key) is not int or key <= 0:
        return False
    actual = await AmoRemote(amocrm).request("get", f"/api/v4/tasks/{key}")
    return (type(actual.get("id")) is int and actual["id"] == key
            and type(actual.get("entity_id")) is int and actual["entity_id"] == lead_id
            and actual.get("entity_type") == "leads" and actual.get("task_type_id") == 1
            and actual.get("complete_till") == int(due.timestamp()) and actual.get("text") == text)


async def handle_callback_request(
    name: str, phone: str, tracking: Dict[str, str],
    amocrm: Any = None, now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Process one durably accepted, normalized request."""
    from src.services.core.crm.amocrm.phone_lookup import PhoneLookupError, checked_writes
    from src.services.core.leads import lead_source

    result: Dict[str, Any] = {"lead_id": None, "alert": False, "task": False}
    now = now or get_local_now()
    sla = _sla_minutes()
    amocrm = amocrm if amocrm is not None else _get_amocrm()
    try:
        with checked_writes():
            lead_id = await amocrm.ensure_lead(
                name=f"Sayt: qoʻngʻiroq soʻrovi — {name or phone}"[:250], phone=phone,
                note=build_note(name, phone, tracking),
            )
        if type(lead_id) is int and lead_id > 0:
            result["lead_id"] = lead_id
    except PhoneLookupError as exc:
        result["hold"] = exc.reason
    except Exception as exc:
        logger.warning("Callback deal not confirmed: %s", type(exc).__name__)

    try:
        result["source"] = lead_source.classify(tracking)
        await asyncio.to_thread(lead_source.remember_visit, phone, tracking)
        if result["lead_id"]:
            await amocrm.add_lead_tag(result["lead_id"], lead_source.tag_for(result["source"]))
    except Exception as exc:
        logger.warning("Callback attribution not confirmed: %s", type(exc).__name__)

    if is_quiet_hours(now):
        result["reason"] = "quiet_hours"
    else:
        try:
            result["alert"] = await _send_alert(build_alert(name, phone, tracking, result["lead_id"], sla))
        except Exception as exc:
            logger.warning("Callback alert not confirmed: %s", type(exc).__name__)
    if result["lead_id"]:
        try:
            result["task"] = await _callback_task(amocrm, result["lead_id"], phone, now, sla)
        except Exception as exc:
            logger.warning("Callback task not confirmed: %s", type(exc).__name__)
    return result
