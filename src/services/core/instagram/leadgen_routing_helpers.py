"""Formatting, tagging, and standalone-lead helpers for Facebook Lead Ads routing."""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, List, Optional, Tuple

import structlog

from src.services.core.crm.amocrm_pipeline_config import (
    TARGET_LEADS_INHOUSE_NEW_STATUS_ID,
    TARGET_LEADS_INHOUSE_PIPELINE_ID,
    TARGET_LEAD_TAG,
    UTC_PIPELINE_ID,
)
from src.services.core.instagram.leadgen_formatter import (
    build_leadgen_note as _fmt_build_note,
    build_telegram_message as _fmt_build_tg,
)
from src.services.core.instagram.leadgen_parser import (
    _excluded_leadgen_keys,
    _is_phone_field,
)
from src.services.core.marketing.meta_capi_triggers import lead_card_markup
from src.time_utils import get_local_now

logger = structlog.get_logger("MetaLeadgenRouter")

DESTINATION_LABELS = {"inhouse": "🏠 Inhouse (Jon Branding)", "utc": "🌐 UTC Outsource"}
PIPELINE_LABELS = {"inhouse": "Sotuv Boʻlimi", "utc": "UTC"}


def build_leadgen_note(
    leadgen_id: str, payload: Dict[str, Any], fields: Dict[str, str], ad_name: Optional[str] = None,
) -> str:
    """Format leadgen note using leadgen_formatter with excluded contact keys."""
    return _fmt_build_note(leadgen_id, payload, fields, _excluded_leadgen_keys(fields), ad_name=ad_name)


def build_telegram_message(
    leadgen_id: str, lead_id: Optional[int], name: str, phone: str, email: str,
    fields: Dict[str, str], cost_per_lead: Optional[float] = None, ad_name: Optional[str] = None,
    pipeline_name: Optional[str] = None, destination_label: Optional[str] = None, repeat: bool = False,
) -> str:
    """Format clean Telegram alert using leadgen_formatter."""
    return _fmt_build_tg(
        leadgen_id, lead_id, name, phone, email, fields,
        _excluded_leadgen_keys(fields), cost_per_lead=cost_per_lead, ad_name=ad_name,
        pipeline_name=pipeline_name, destination_label=destination_label, repeat=repeat,
    )


def destination_for_pipeline(pipeline_id: Any) -> Optional[str]:
    """Map an existing AmoCRM pipeline back to its split bucket (None = neither)."""
    try:
        pid = int(pipeline_id)
    except (TypeError, ValueError):
        return None
    if pid == int(TARGET_LEADS_INHOUSE_PIPELINE_ID):
        return "inhouse"
    if pid == int(UTC_PIPELINE_ID):
        return "utc"
    return None


def _secret_text(value: Any) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value or "").strip()


def _unresolved_phone_text(field_data) -> str:
    """Telefon savoliga mijoz yozgan, ammo raqam sifatida oʻqilmagan javoblar (sotuvchi uchun)."""
    from .leadgen_phone import _shown

    seen = []
    for item in field_data or []:
        if not isinstance(item, dict) or not _is_phone_field(str(item.get("name") or "")):
            continue
        values = item.get("values") if isinstance(item.get("values"), list) else [item.get("value")]
        for value in values:
            if value is not None and str(value).strip():
                seen.append(_shown(value))
    if not seen:
        return "telefon raqami yoʻq"
    return "; ".join(f"xato yozilgan: {v}" for v in dict.fromkeys(seen))


async def _open_without_phone(amocrm, deal_name, note, custom_fields):
    """Raqami aniqlanmagan lid ham bitim boʻladi: kontaktsiz, Sotuv → Yangi."""
    try:
        lead_id = await amocrm.create_standalone_lead(
            name=deal_name,
            pipeline_id=TARGET_LEADS_INHOUSE_PIPELINE_ID,
            status_id=TARGET_LEADS_INHOUSE_NEW_STATUS_ID,
            custom_fields=custom_fields,
            tags=["hunter:meta_lead_ads"],
            note="[Hunter] Manba: meta_lead_ads. Telefon raqami aniqlanmadi, mijoz javobini tekshiring.\n" + note,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[META LEADGEN] Raqamsiz bitim ochilmadi", error=type(exc).__name__)
        return None
    return lead_id if type(lead_id) is int and lead_id > 0 else None


def build_lead_tags(
    dest_tag: str,
    *,
    existing_lead: bool,
    has_extra_phone: bool,
    ad_name: Optional[str],
) -> List[str]:
    tags = [TARGET_LEAD_TAG, "Facebook Lead Ads", "Oisha", f"taqsimot:{dest_tag}", "manba:reklama"]
    if existing_lead:
        tags.append("qayta_murojaat")
    if has_extra_phone:
        tags.append("telefon_tekshirilsin")
    if ad_name:
        tags.append(f"reklama:{ad_name.lower()}")
    return tags


async def resolve_creative_url(ad_id: str, ad_name: Optional[str]) -> Optional[str]:
    from src.services.core.marketing.meta_ads_client import MetaAdsClient, get_creative_url

    creative_url = None
    if ad_id:
        meta_ads = MetaAdsClient()
        creative_url = await asyncio.to_thread(meta_ads.get_ad_creative_url, str(ad_id))
    if not creative_url and ad_name:
        creative_url = get_creative_url(ad_name)
    return creative_url


def build_telegram_alert(
    leadgen_id: str,
    lead_id: Optional[int],
    name: str,
    phone: str,
    email: str,
    fields: Dict[str, str],
    *,
    cost_per_lead: Optional[float],
    ad_name: Optional[str],
    destination: str,
    dest_label: str,
    existing_lead: bool,
    replayed: bool,
    creative_url: Optional[str],
    settings_obj: Any,
    build_message_fn: Callable[..., str] = build_telegram_message,
) -> Tuple[str, Dict[str, Any]]:
    telegram_text = build_message_fn(
        leadgen_id, lead_id, name, phone, email, fields,
        cost_per_lead=cost_per_lead, ad_name=ad_name,
        pipeline_name=PIPELINE_LABELS[destination], destination_label=dest_label,
        repeat=bool(existing_lead),
    )
    buttons = []
    if creative_url:
        buttons.append({"text": "🎬 Kreativ", "url": creative_url})
    if lead_id:
        buttons.append({"text": "🧾 AmoCRM bitimi", "url": f"https://jonbranding.amocrm.ru/leads/detail/{lead_id}"})
    reply_markup = lead_card_markup(buttons, leadgen_id)
    if lead_id and not existing_lead and not replayed and destination == "inhouse":
        from src.services.core.leads.owner_claim import SALES_GROUP_ID, facebook_button
        from src.services.core.leads.seller_availability import mentions

        if getattr(settings_obj, "TARGET_LEADS_GROUP_ID", None) == SALES_GROUP_ID:
            telegram_text += f"\n\n🙋 <b>Kim oladi?</b> {mentions(get_local_now())}"
            reply_markup["inline_keyboard"].append([facebook_button(lead_id)])
    return telegram_text, reply_markup
