"""
Helper functions for formatting AmoCRM task notifications.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from src.private_identity import real_id

logger = logging.getLogger('AmoCRMTaskNotifier')

DEFAULT_FORWARD_GROUP_ID = real_id(-1009000001001)
DEFAULT_FORWARD_TOPIC_ID = 443
DEFAULT_SUBDOMAIN = "jonbranding"

PIPELINE_MAP = {
    11162698: "Sotuv",
    11162702: "[ARXIV] 2. CLOSER",
    11295630: "[ARXIV] Target LEADs",
    11322658: "UTC",
    10123318: "Farmer",
    10427390: "Sifat Nazorati",
    10947042: "Reactivation",
    10947046: "Partnership",
}

STATUS_MAP = {
    87609510: "Неразобранное",
    89067962: "Yangi LEads",
    87609514: "Yangi",
    87609518: "Aloqa",
    87609522: "Kvalifikatsiya",
    87609526: "Uchrashuv",
    88871062: "KP",
    88871066: "Muzokara",
    88871070: "Avans kutilmoqda",
    87609534: "Uchrashuv oʻtdi",
    87609538: "KP / Taklif",
    87609542: "Muzokara",
    87609546: "Shartnoma tayyorlanmoqda",
    87609550: "Avans kutilmoqda",
    142: "Успешно реализовано",
    143: "Закрыто и не реализовано",
}

TASK_TYPE_MAP = {
    1: "📞 Qoʻngʻiroq",
    2: "🤝 Uchrashuv",
    3: "✉️ Xat",
    4061818: "⏰ Eslatma",
    4082430: "💳 Toʻlov olish",
    4266998: "📂 Portfolio Send",
    4267854: "📝 Vazifa",
}


def _format_timestamp(ts: Optional[int | float]) -> str:
    """Format unix timestamp into Tashkent local time string."""
    if not ts:
        return "Nomaʼlum"
    try:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
        return dt.strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(ts)

def _format_price(price: Any) -> Optional[str]:
    """Format price in readable sum."""
    if not price:
        return None
    try:
        val = int(price)
        if val <= 0:
            return None
        return f"{val:,}".replace(",", " ") + " soʻm"
    except (ValueError, TypeError):
        return str(price)

def _extract_custom_field_value(entity: Dict[str, Any], field_id: int) -> Optional[str]:
    """Extract custom field value by field_id."""
    cfs = entity.get("custom_fields_values") or []
    for cf in cfs:
        if cf.get("field_id") == field_id:
            values = cf.get("values") or []
            if values and isinstance(values, list):
                val_obj = values[0]
                if isinstance(val_obj, dict):
                    return val_obj.get("value")
                return str(val_obj)
    return None


def _alert_title(alert_type: str) -> str:
    if alert_type == "overdue":
        return "⚠️ <b>Muddati oʻtgan vazifa</b>"
    elif alert_type == "new":
        return "📋 <b>Yangi vazifa biriktirildi</b>"
    return "🔔 <b>Vazifa vaqti keldi</b>"


def _resolve_stage(lead_data: Optional[Dict[str, Any]]) -> Optional[str]:
    stage_str = None
    if lead_data:
        p_id = lead_data.get("pipeline_id")
        s_id = lead_data.get("status_id")
        p_name = PIPELINE_MAP.get(p_id, f"Voronka #{p_id}" if p_id else "")
        s_name = STATUS_MAP.get(s_id, f"Status #{s_id}" if s_id else "")
        if p_name and s_name:
            stage_str = f"{p_name} ➔ {s_name}"
        elif s_name:
            stage_str = s_name
    return stage_str


def _resolve_custom_fields(
    lead_data: Optional[Dict[str, Any]], contact_data: Optional[Dict[str, Any]]
) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    service_name = None
    source_name = None
    telegram_user = None
    price_str = None

    if lead_data:
        service_name = _extract_custom_field_value(lead_data, 1034671)  # Tanlangan xizmatlar
        source_name = _extract_custom_field_value(lead_data, 1034663)   # Lead manbasi
        telegram_user = _extract_custom_field_value(lead_data, 1037937) # Telegram @username
        price_str = _format_price(lead_data.get("price"))

    if not telegram_user and contact_data:
        telegram_user = _extract_custom_field_value(contact_data, 1340887)
    return service_name, source_name, telegram_user, price_str


def _entity_lines(
    lead_name: Optional[str],
    contact_name: Optional[str],
    phone: Optional[str],
    telegram_user: Optional[str],
    stage_str: Optional[str],
    service_name: Optional[str],
    source_name: Optional[str],
    price_str: Optional[str],
) -> List[str]:
    lines = []
    if lead_name:
        lines.append(f"📌 <b>Bitim:</b> <b>{html.escape(lead_name)}</b>")

    if contact_name and contact_name != lead_name:
        lines.append(f"👤 <b>Mijoz:</b> {html.escape(contact_name)}")

    if phone:
        lines.append(f"📞 <b>Telefon:</b> {html.escape(phone)}")

    if telegram_user:
        clean_tg = telegram_user.lstrip("@").strip()
        tg_link = f'<a href="https://t.me/{html.escape(clean_tg)}">@{html.escape(clean_tg)}</a>'
        lines.append(f"💬 <b>Telegram:</b> {tg_link}")

    if stage_str:
        lines.append(f"📊 <b>Bosqich:</b> {html.escape(stage_str)}")

    if service_name:
        lines.append(f"🎯 <b>Xizmat:</b> {html.escape(service_name)}")

    if source_name:
        lines.append(f"📍 <b>Manba:</b> {html.escape(source_name)}")

    if price_str:
        lines.append(f"💰 <b>Byudjet:</b> {html.escape(price_str)}")
    return lines


def _task_lines(task: Dict[str, Any], responsible_name: Optional[str]) -> List[str]:
    task_type_id = task.get("task_type_id") or task.get("task_type")
    task_type_str = TASK_TYPE_MAP.get(task_type_id, "📝 Vazifa" if task_type_id else None)
    task_text = (task.get("text") or "").strip() or "Vazifa matni koʻrsatilmagan"
    safe_task_text = html.escape(task_text)
    safe_resp_name = html.escape(responsible_name or "Masʼul xodim")
    due_str = _format_timestamp(task.get("complete_till"))

    lines = [""]
    if task_type_str:
        lines.append(f"🏷️ <b>Vazifa turi:</b> {task_type_str}")
    lines.append(f"📝 <b>Vazifa:</b> {safe_task_text}")
    lines.append(f"👤 <b>Masʼul:</b> {safe_resp_name}")
    lines.append(f"⏰ <b>Muddat:</b> {due_str}")
    return lines


def _crm_buttons(entity_type: Any, entity_id: Any, subdomain: str) -> Optional[List[List[Dict[str, str]]]]:
    button_row = []
    if entity_id:
        url_path = "leads" if entity_type in ("leads", 2) else "contacts"
        crm_url = f"https://{subdomain}.amocrm.ru/{url_path}/detail/{entity_id}"
        button_row.append({"text": "🌐 amoCRMda ochish", "url": crm_url})

    return [button_row] if button_row else None


def format_task_notification(
    task: Dict[str, Any],
    lead_or_contact: Optional[Dict[str, Any]] = None,
    contact_details: Optional[Dict[str, Any]] = None,
    phone: Optional[str] = None,
    responsible_name: Optional[str] = None,
    alert_type: str = "due",
    subdomain: str = DEFAULT_SUBDOMAIN,
) -> Tuple[str, Optional[List[List[Dict[str, str]]]]]:
    """Format task alert into a rich, fully-detailed HTML message with amoCRM link button.

    alert_type: 'due' | 'overdue' | 'new'
    """
    title_header = _alert_title(alert_type)

    entity_type = task.get("entity_type") or "leads"
    entity_id = task.get("entity_id")
    if not entity_id and "element_id" in task:
        entity_id = task.get("element_id")

    lead_data = lead_or_contact if entity_type in ("leads", 2) else None
    contact_data = contact_details or (lead_or_contact if entity_type in ("contacts", 1) else None)

    lead_name = lead_data.get("name") if lead_data else ("Nomaʼlum" if entity_type in ("leads", 2) else None)
    contact_name = contact_data.get("name") if contact_data else None

    # Resolve phone
    if not phone and contact_data:
        phone = contact_data.get("phone")

    stage_str = _resolve_stage(lead_data)
    service_name, source_name, telegram_user, price_str = _resolve_custom_fields(lead_data, contact_data)

    lines = [title_header, ""]
    lines += _entity_lines(
        lead_name, contact_name, phone, telegram_user,
        stage_str, service_name, source_name, price_str,
    )
    lines += _task_lines(task, responsible_name)

    msg = "\n".join(lines)
    return msg, _crm_buttons(entity_type, entity_id, subdomain)
