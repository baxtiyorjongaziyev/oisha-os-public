"""Facebook Lead Ads webhook routing to AmoCRM."""
from __future__ import annotations

import asyncio
import datetime
import os
from typing import Any, Dict, Optional

import requests
import structlog

from src.settings import settings
from src.services.core.crm.amocrm_pipeline_config import (
    UTC_PIPELINE_ID,
    TARGET_LEADS_INHOUSE_PIPELINE_ID,
    TARGET_LEADS_INHOUSE_NEW_STATUS_ID,
    TARGET_LEAD_TAG,
)
from src.services.core.instagram.graph_client import InstagramGraphClient
from src.services.core.instagram.leadgen_formatter import (  # noqa: F401
    clean_form_key,
    humanize_question,
    humanize_answer,
    build_leadgen_note as _fmt_build_note,
    build_telegram_message as _fmt_build_tg,
)
from src.services.core.instagram.leadgen_custom_fields import extract_lead_custom_fields
from src.services.core.instagram import leadgen_capi
from src.services.core.instagram.leadgen_dedup import is_leadgen_processed, mark_leadgen_processed
from src.services.core.instagram.leadgen_sheets import append_lead_to_sheet
from src.services.core.instagram.leadgen_checkpoints import DeliveryReview, intake_status
from src.services.core.instagram.leadgen_delivery import (  # noqa: F401
    _ROUTING_LOCK,
    save_crm_checkpoint,
    record_delivery_status,
    mark_channel_delivered,
    get_lead_destination,
    get_next_lead_destination,
    try_claim_leadgen,
)
from src.services.core.instagram.leadgen_routing_helpers import (  # noqa: F401
    DESTINATION_LABELS,
    PIPELINE_LABELS,
    _open_without_phone,
    _secret_text,
    _unresolved_phone_text,
    build_lead_tags,
    build_leadgen_note,
    build_telegram_alert,
    build_telegram_message,
    destination_for_pipeline,
    resolve_creative_url,
)
from src.services.core.marketing.ad_name_resolver import resolve_ad_name
from src.services.core.marketing.attribution_store import save_attribution
from src.services.core.marketing.lead_cost_estimator import estimate_cost_per_lead
from src.services.core.marketing.meta_capi_triggers import lead_card_markup  # noqa: F401
from src.time_utils import get_local_now  # noqa: F401

logger = structlog.get_logger("MetaLeadgenRouter")

from src.services.core.instagram.leadgen_parser import (  # noqa: F401, E402
    NAME_KEYS,
    PHONE_KEYS,
    EMAIL_KEYS,
    _clean_key,
    _field_value,
    flatten_field_data,
    parse_form,
    _is_name_field,
    _is_phone_field,
    _is_email_field,
    _pick_name,
    _pick_phone,
    _pick,
    EXTRA_PHONE_KEY,
    _excluded_leadgen_keys,
    resolve_lead_created_at,
)


def _notify_telegram(text: str, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    chat_id = getattr(settings, "TARGET_LEADS_GROUP_ID", None) or os.getenv("TARGET_LEADS_GROUP_ID")
    bot_token = _secret_text(getattr(settings, "BOT_TOKEN", None)) or os.getenv("BOT_TOKEN", "").strip()
    if not chat_id or not bot_token:
        logger.warning("[META LEADGEN] Telegram notification skipped: missing config")
        return False

    payload: Dict[str, Any] = {
        "chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True,
    }
    topic_id = getattr(settings, "TARGET_LEADS_TOPIC_ID", None) or os.getenv("TARGET_LEADS_TOPIC_ID")
    if topic_id is not None:
        payload["message_thread_id"] = topic_id
    if reply_markup:
        payload["reply_markup"] = reply_markup

    try:
        res = requests.post(f"https://api.telegram.org/bot{bot_token}/sendMessage", json=payload, timeout=10)
        return res.status_code == 200
    except requests.RequestException as exc:
        logger.warning("[META LEADGEN] Telegram notification failed", error=type(exc).__name__)
        return False


def _fetch_leadgen_payload(leadgen_id: str, token: str) -> Dict[str, Any]:
    api_version = os.environ.get("META_GRAPH_API_VERSION", "").strip() or "v19.0"
    url = f"https://graph.facebook.com/{api_version}/{leadgen_id}"
    params = {
        "fields": "created_time,field_data,form_id,ad_id,campaign_id,campaign_name",
        "access_token": token,
    }
    response = requests.get(url, params=params, timeout=15)
    if response.status_code >= 400:
        logger.warning("[META LEADGEN] Graph fetch failed", status=response.status_code)
        return {}
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _amocrm_instance() -> Any:
    try:
        from src.api.routes.state import api_state
        if api_state.amocrm_instance:
            return api_state.amocrm_instance
    except Exception:
        pass

    from src.services.core.crm.amocrm.sync import AmoCRMSync
    return AmoCRMSync()


async def _prior_delivery(mid):
    try:
        prior = await asyncio.to_thread(intake_status, mid)
    except DeliveryReview:
        return {"ok": False, "skipped": True, "leadgen_id": mid, "reason": "delivery_review"}
    if prior is None:
        return None
    if prior.complete:
        mark_leadgen_processed(mid, lead_id=prior.lead_id)
    return {"ok": prior.complete, "skipped": True, "leadgen_id": mid,
            "lead_id": prior.lead_id, "reason": "archived" if prior.archived else "checkpoint"}


async def route_leadgen_event(value: Dict[str, Any], access_token: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    async with _ROUTING_LOCK:
        return await _route_leadgen_event(value, access_token, force)


async def _route_leadgen_event(value: Dict[str, Any], access_token: Optional[str], force: bool) -> Dict[str, Any]:
    """Fetch a Facebook Lead Ads submission and create/update an AmoCRM lead."""
    leadgen_id = str(value.get("leadgen_id") or value.get("lead_id") or "").strip()
    if not leadgen_id:
        return {"ok": False, "reason": "missing_leadgen_id"}

    prior = await _prior_delivery(leadgen_id)
    if prior is not None:
        return prior

    if not force and is_leadgen_processed(leadgen_id):
        logger.info("[META LEADGEN] Lead already processed, skipping duplicate", leadgen_id=leadgen_id)
        return {"ok": True, "leadgen_id": leadgen_id, "skipped": True}

    if not force:
        claimed = await asyncio.to_thread(try_claim_leadgen, leadgen_id, os.getpid())
        if not claimed:
            logger.info("[META LEADGEN] Lead already claimed by another worker, skipping duplicate", leadgen_id=leadgen_id)
            return {"ok": True, "leadgen_id": leadgen_id, "skipped": True, "reason": "already_claimed"}

    token = access_token or InstagramGraphClient().access_token
    if not token:
        return {"ok": False, "reason": "missing_meta_token"}
    payload = value if value.get("field_data") else {}
    if not payload:
        payload = await asyncio.to_thread(_fetch_leadgen_payload, leadgen_id, token)
    fields, problem = parse_form(payload.get("field_data") or [])
    if problem:
        from .leadgen_receipts import hold_phone

        # Diagnostika qoladi, lekin lid toʻxtamaydi: bitim raqamsiz ochiladi va
        # sotuvchi mijoz yozgan javobni koʻrib, raqamni oʻzi tekshiradi.
        await hold_phone(leadgen_id, problem)
    if not fields and not problem:
        return {"ok": False, "reason": "missing_field_data", "leadgen_id": leadgen_id}
    name = _pick_name(fields) or "Facebook Lead Ads"
    phone = "" if problem else _pick_phone(fields)
    if not phone:
        fields.setdefault(EXTRA_PHONE_KEY, _unresolved_phone_text(payload.get("field_data") or []))
    email = _pick(fields, EMAIL_KEYS)

    merged_payload = {**value, **payload}
    ad_id = str(merged_payload.get("ad_id") or "")
    ad_name = await asyncio.to_thread(resolve_ad_name, ad_id)
    if ad_id and not merged_payload.get("campaign_id"):
        from src.services.core.marketing.meta_ads_client import MetaAdsClient
        cid, cname = await asyncio.to_thread(MetaAdsClient().get_ad_campaign, ad_id)
        merged_payload["campaign_id"] = cid
        merged_payload["campaign_name"] = merged_payload.get("campaign_name") or cname

    note = build_leadgen_note(leadgen_id, merged_payload, fields, ad_name=ad_name)
    custom_fields = extract_lead_custom_fields(fields, leadgen_id=leadgen_id)
    amocrm = _amocrm_instance()
    deal_name = f"{name} | 🎬 {ad_name}" if ad_name else name

    # Another worker may have committed during the form fetch. The watchdog owns pending channels.
    prior = await _prior_delivery(leadgen_id)
    if prior is not None:
        return prior

    # Owner qarori (2026-10-20): Meta Lead Ads lidlari faqat Sotuv → Yangi LEads.
    # inhouse/UTC 50/50 taqsimoti oʻchirildi. Yozuv Hunter yagona yozuvchisi orqali:
    # dedup (telefon + leadgen_id), aktiv bitim boʻlsa faqat izoh.
    destination, advance_rotation = "inhouse", False
    target_pipeline_id = TARGET_LEADS_INHOUSE_PIPELINE_ID
    target_status_id = TARGET_LEADS_INHOUSE_NEW_STATUS_ID
    dest_tag = "inhouse"
    dest_label = DESTINATION_LABELS[destination]
    from src.database_pool import db_pool
    from src.services.core.leads.hunter import Candidate, HunterWriter
    from .leadgen_quota import submit_meta

    if phone:
        written = await submit_meta(
            HunterWriter(amocrm, db_pool),
            Candidate(
                source="meta_lead_ads",
                name=deal_name,
                phone=phone,
                external_id=f"leadgen:{leadgen_id}",
                note=note,
                custom_fields=custom_fields,
            )
        )
        lead_id = written.lead_id if written.ok else None
        existing_lead = written.state == "duplicate"
        replayed = written.replayed
    else:
        from .leadgen_receipts import receipt

        # Oldin raqam bilan yozish boshlangan boʻlsa (natijasi nomaʼlum), ikkinchi bitim ochilmaydi.
        if await asyncio.to_thread(receipt, leadgen_id):
            return {"ok": False, "reason": problem or "missing_phone", "leadgen_id": leadgen_id}
        lead_id = await _open_without_phone(amocrm, deal_name, note, custom_fields)
        existing_lead = replayed = False

    if not lead_id:
        return {"ok": False, "reason": "crm_delivery_failed", "leadgen_id": leadgen_id}

    created_at = resolve_lead_created_at(merged_payload)
    await asyncio.to_thread(
        save_attribution,
        leadgen_id,
        int(lead_id),
        str(merged_payload.get("campaign_id") or ""),
        str(merged_payload.get("campaign_name") or ""),
        str(merged_payload.get("ad_id") or ""),
        str(merged_payload.get("form_id") or ""),
        created_at,
    )

    await asyncio.to_thread(
        save_crm_checkpoint, leadgen_id, int(lead_id),
        destination=destination, advance_rotation=advance_rotation,
        queue_capi=leadgen_capi.is_enabled(),
        event_time=int(datetime.datetime.fromisoformat(created_at).timestamp()),
    )
    leadgen_capi.schedule_lead_event(leadgen_id, int(lead_id), phone=phone or "", email=email or "")
    if not existing_lead and not replayed:
        await amocrm.update_lead_status(
            int(lead_id),
            target_status_id,
            pipeline_id=target_pipeline_id,
        )
    tags = build_lead_tags(
        dest_tag,
        existing_lead=bool(existing_lead),
        has_extra_phone=bool(fields.get(EXTRA_PHONE_KEY)),
        ad_name=ad_name,
    )
    for t in tags:
        await amocrm.add_lead_tag(int(lead_id), t)

    creative_url = await resolve_creative_url(ad_id, ad_name)
    if email:
        await asyncio.to_thread(amocrm.add_lead_note, int(lead_id), f"Email: {email}")
    if creative_url:
        await asyncio.to_thread(amocrm.add_lead_note, int(lead_id), f"🎬 Reklama videosi: {creative_url}")

    campaign_id = str(merged_payload.get("campaign_id") or "")
    cost_per_lead = await asyncio.to_thread(estimate_cost_per_lead, campaign_id)
    telegram_text, reply_markup = build_telegram_alert(
        leadgen_id, lead_id, name, phone, email, fields,
        cost_per_lead=cost_per_lead, ad_name=ad_name, destination=destination,
        dest_label=dest_label, existing_lead=bool(existing_lead), replayed=bool(replayed),
        creative_url=creative_url, settings_obj=settings, build_message_fn=build_telegram_message,
    )
    telegram_ok = await asyncio.to_thread(_notify_telegram, telegram_text, reply_markup=reply_markup)
    if telegram_ok:
        await asyncio.to_thread(mark_channel_delivered, leadgen_id, "telegram")

    form_title = str(merged_payload.get("form_name") or merged_payload.get("form_id") or "")
    sheets_ok = await asyncio.to_thread(
        append_lead_to_sheet,
        leadgen_id, int(lead_id) if lead_id else None, fields, form_title,
        ad_name=ad_name, creative_url=creative_url, destination=destination,
    )

    await asyncio.to_thread(
        record_delivery_status,
        leadgen_id, int(lead_id) if lead_id else None,
        bool(lead_id), bool(sheets_ok), bool(telegram_ok),
        destination=destination,
    )
    if telegram_ok and sheets_ok and lead_id:
        mark_leadgen_processed(leadgen_id, lead_id=int(lead_id))

    logger.info(
        "[META LEADGEN] Routed Facebook lead",
        leadgen_id=leadgen_id,
        lead_id=lead_id,
        destination=destination,
        sheets_ok=bool(sheets_ok),
        tg_ok=bool(telegram_ok),
    )
    return {
        "ok": bool(lead_id) and telegram_ok and bool(sheets_ok),
        "lead_id": lead_id,
        "leadgen_id": leadgen_id,
        "destination": destination,
        "telegram_notified": telegram_ok,
        "sheets_appended": bool(sheets_ok),
    }
