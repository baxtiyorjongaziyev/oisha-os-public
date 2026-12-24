"""Meta Conversions API — CRM (Conversion Leads) eventlari.

Lead Ads lidining keyingi taqdirini (QualifiedLead / Purchase) Meta dataset'iga
qaytaradi: `POST graph.facebook.com/{version}/{dataset_id}/events`.
`META_CAPI_ENABLED=False` (default) bo'lsa hech narsa yuborilmaydi.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
import time
from typing import Any, Dict, Optional

import requests

from src.services.core.marketing import meta_capi_store as store
from src.services.core.tool_registry import ToolResult

logger = logging.getLogger(__name__)

TOOL_NAME = "meta_capi"
SUPPORTED_EVENTS = {"Lead", "QualifiedLead", "Purchase", "Disqualified"}
LEAD_EVENT_SOURCE = "Oisha-OS"
_RETRIES = 3
_BACKOFF_SEC = 1.0


def _secret(value: Any) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value or "").strip()


def _config() -> Dict[str, Any]:
    from src.settings import settings
    return {
        "enabled": bool(getattr(settings, "META_CAPI_ENABLED", False)),
        "dataset_id": str(getattr(settings, "META_CAPI_DATASET_ID", None) or "").strip(),
        "token": _secret(getattr(settings, "META_CAPI_ACCESS_TOKEN", None)),
        "test_code": str(getattr(settings, "META_CAPI_TEST_EVENT_CODE", None) or "").strip(),
        "version": os.getenv("META_CAPI_GRAPH_VERSION", "v21.0").strip() or "v21.0",
    }


def is_enabled() -> bool:
    cfg = _config()
    return bool(cfg["enabled"] and cfg["dataset_id"] and cfg["token"])


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    # Meta E.164 kutadi (country code bilan): 901234567 -> 998901234567.
    if len(digits) == 9:
        digits = "998" + digits
    return _sha256(digits) if digits else ""


def hash_email(email: str) -> str:
    clean = (email or "").strip().lower()
    return _sha256(clean) if clean else ""


def build_event(
    leadgen_id: str, event_name: str, value: Optional[float] = None, currency: str = "UZS",
    phone: str = "", email: str = "", event_time: Optional[int] = None,
) -> Dict[str, Any]:
    """Meta CRM event payload (bitta event)."""
    user_data: Dict[str, Any] = {"lead_id": str(leadgen_id)}
    if phone and hash_phone(phone):
        user_data["ph"] = [hash_phone(phone)]
    if email and hash_email(email):
        user_data["em"] = [hash_email(email)]
    custom_data: Dict[str, Any] = {"event_source": "crm", "lead_event_source": LEAD_EVENT_SOURCE}
    if event_name == "Purchase":
        custom_data["value"] = float(value or 0)
        custom_data["currency"] = currency
    return {
        "event_name": event_name,
        # Deterministik ID: tarmoq xatosidan keyingi retry Meta'da dublikat bo'lmaydi.
        "event_id": f"crm-{leadgen_id}-{event_name}",
        "event_time": int(event_time or time.time()),
        "action_source": "system_generated",
        "user_data": user_data,
        "custom_data": custom_data,
    }


def _post_events(cfg: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    url = f"https://graph.facebook.com/{cfg['version']}/{cfg['dataset_id']}/events"
    body: Dict[str, Any] = {"data": [event], "access_token": cfg["token"]}
    if cfg["test_code"]:
        body["test_event_code"] = cfg["test_code"]
    last_error = ""
    attempts = 1 if cfg.get("single_attempt") else _RETRIES
    for attempt in range(attempts):
        try:
            res = requests.post(url, json=body, timeout=15)
            if res.status_code == 200:
                return {"ok": True, "response": res.json()}
            last_error = f"HTTP {res.status_code}"
            if 400 <= res.status_code < 500 and res.status_code != 429:
                break  # validatsiya xatosi — qayta urinish foydasiz
        except requests.RequestException as exc:
            last_error = type(exc).__name__
        if attempt < attempts - 1:
            time.sleep(_BACKOFF_SEC * (2 ** attempt))
    return {"ok": False, "error": last_error}


def accepted(result):
    response = result.get("response")
    count = response.get("events_received") if isinstance(response, dict) else None
    return bool(result.get("ok")) and type(count) is int and count == 1


async def _post_claim(cfg, event):
    if event["event_time"] < int(time.time()) - 7 * 86400:
        return False, "event_expired", {}
    if event["event_time"] > int(time.time()):
        return False, "future_event", {}
    try:
        result = await asyncio.to_thread(_post_events, cfg, event)
    except (OSError, ValueError, requests.RequestException):
        return False, "transport_failure", {}
    if accepted(result):
        return True, "", result["response"]
    error = result.get("error") or "event_acceptance_unconfirmed"
    if not re.fullmatch(r"HTTP [0-9]{3}|event_acceptance_unconfirmed", error):
        error = "transport_failure"
    return False, error, {}


async def retry_outcomes():
    if not is_enabled():
        return
    for row in await store.due_outcomes(_config()):
        await send_crm_event(
            row["leadgen_id"], row["event_name"], row["amo_lead_id"],
            value=row["amount"], source=row["source"],
        )


async def _local_lead(mid, lid, cfg, meta, phone, email):
    from ..instagram import leadgen_capi_receipts as receipts

    local = await asyncio.to_thread(receipts.claim, mid, lid, store.target(cfg))
    if local is None:
        return None
    if local[0] != "claimed":
        sent = local[0] == "sent"
        return ToolResult(TOOL_NAME, sent, status="duplicate" if sent else "held", reason=local[0], metadata=meta)
    event = build_event(mid, "Lead", phone=phone, email=email, event_time=local[1])
    try:
        result = await asyncio.to_thread(_post_events, dict(cfg, single_attempt=True), event)
    except (OSError, ValueError, requests.RequestException):
        result = {"ok": False, "error": "transport_failure"}
    ok = accepted(result)
    error = result.get("error", "") if not result.get("ok") else ""
    error = error if re.fullmatch(r"HTTP [0-9]{3}", error or "") else "event_acceptance_unconfirmed"
    await asyncio.to_thread(receipts.finish, mid, lid, {"ok": ok, "error": "" if ok else error})
    if ok:
        logger.info("[META CAPI] Lead yuborildi: leadgen_id=%s (leadgen_router) events_received=1", mid)
        return ToolResult(TOOL_NAME, True, status="sent", sent_count=1, metadata=meta, raw=result["response"])
    return ToolResult(TOOL_NAME, False, status="failed", reason=error, metadata=meta)


async def send_crm_event(
    leadgen_id: str, event_name: str, amo_lead_id: Optional[int] = None,
    value: Optional[float] = None, phone: str = "", email: str = "", source: str = "",
    event_time: int | None = None,
) -> ToolResult:
    """Bitta CRM eventini idempotent yuboradi."""
    leadgen_id = str(leadgen_id or "").strip()
    meta = {"leadgen_id": leadgen_id, "event_name": event_name, "source": source}
    if event_name not in SUPPORTED_EVENTS or not leadgen_id:
        return ToolResult(TOOL_NAME, False, status="invalid", reason="bad_event", metadata=meta)
    if not is_enabled():
        return ToolResult(TOOL_NAME, False, status="disabled", reason="capi_disabled", metadata=meta)
    if event_name == "Purchase" and (value is None or not math.isfinite(value) or value <= 0):
        return ToolResult(TOOL_NAME, False, status="invalid", reason="purchase_value_required", metadata=meta)
    cfg = _config()
    if event_time is not None and (type(event_time) is not int or event_time <= 0):
        return ToolResult(TOOL_NAME, False, status="invalid", reason="bad_event_time", metadata=meta)
    if event_name == "Lead":
        local = await _local_lead(leadgen_id, amo_lead_id, cfg, meta, phone, email)
        if local is not None:
            return local
    claim = await store.claim_event(
        leadgen_id, event_name, amo_lead_id, source, cfg=cfg, amount=value, event_time=event_time,
    )
    if not claim:
        status = await store.get_event_status(leadgen_id, event_name, cfg=cfg, lead_id=amo_lead_id)
        if status == "historical_sent":
            return ToolResult(TOOL_NAME, True, status="duplicate", reason="historical_sent", metadata=meta)
        if status == "sent":
            return ToolResult(TOOL_NAME, True, status="duplicate", reason="already_sent", metadata=meta)
        return ToolResult(TOOL_NAME, False, status="pending", reason="unconfirmed", metadata=meta)

    event = build_event(leadgen_id, event_name, value=claim["amount"], phone=phone,
                        email=email, event_time=claim["event_time"])
    ok, error, response = await _post_claim(cfg, event)
    if not await store.mark_result(leadgen_id, event_name, ok, error, claim=claim):
        return ToolResult(TOOL_NAME, False, status="pending", reason="lease_lost", metadata=meta)
    if ok:
        logger.info("[META CAPI] %s yuborildi: leadgen_id=%s (%s) events_received=1", event_name, leadgen_id, source)
        return ToolResult(TOOL_NAME, True, status="sent", sent_count=1, metadata=meta,
                          raw=response)
    logger.warning("[META CAPI] %s xato: leadgen_id=%s %s", event_name, leadgen_id, error)
    return ToolResult(TOOL_NAME, False, status="failed", reason=error, metadata=meta)
