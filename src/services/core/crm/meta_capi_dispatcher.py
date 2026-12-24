"""CRM stage transitions -> Meta Conversions API (CAPI) dispatcher."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from typing import Any, Callable, Dict, Optional

import requests

logger = logging.getLogger("MetaCAPIDispatcher")

_STAGE_TO_EVENT: Dict[str, str] = {
    "qualified": "Lead",
    "sifatli": "Lead",
    "kvalifikatsiya": "Lead",
    "meeting": "Schedule",
    "uchrashuv": "Schedule",
    "won": "Purchase",
    "sotuv": "Purchase",
    "yopildi": "Purchase",
}
_SKIP_STAGES = frozenset({"spam", "sifatsiz", "junk", "lost", "yopilmadi"})


def _sha256_norm(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()


def _normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D+", "", phone or "")
    return digits


def map_stage_to_event(stage: str) -> Optional[str]:
    """Map an amoCRM stage name to a Meta CAPI event_name, or None to skip."""
    key = (stage or "").strip().lower()
    if not key or key in _SKIP_STAGES:
        return None
    for token, event_name in _STAGE_TO_EVENT.items():
        if token in key:
            return event_name
    return None


def build_capi_payload(
    *,
    lead_id: int | str,
    stage: str,
    phone: str = "",
    email: str = "",
    fbclid: str = "",
    leadgen_id: str = "",
    value: float = 0.0,
    currency: str = "UZS",
    event_time: Optional[int] = None,
    test_event_code: str = "",
) -> Optional[Dict[str, Any]]:
    """Build a Meta CAPI events payload; returns None if stage should be skipped."""
    event_name = map_stage_to_event(stage)
    if event_name is None:
        return None

    user_data: Dict[str, Any] = {}
    norm_phone = _normalize_phone(phone)
    if norm_phone:
        user_data["ph"] = [_sha256_norm(norm_phone)]
    if (email or "").strip():
        user_data["em"] = [_sha256_norm(email)]
    if (fbclid or "").strip():
        user_data["fbc"] = f"fb.1.{int(event_time or time.time())}.{fbclid.strip()}"
    if (leadgen_id or "").strip():
        user_data["lead_id"] = leadgen_id.strip()

    ts = int(event_time if event_time is not None else time.time())
    event: Dict[str, Any] = {
        "event_name": event_name,
        "event_time": ts,
        "event_id": f"amo_{lead_id}_{event_name.lower()}",
        "action_source": "system_generated",
        "user_data": user_data,
    }
    if event_name == "Purchase" or value > 0:
        event["custom_data"] = {"currency": currency, "value": float(value)}

    body: Dict[str, Any] = {"data": [event]}
    if (test_event_code or "").strip():
        body["test_event_code"] = test_event_code.strip()
    return body


def dispatch_crm_stage_to_capi(
    *,
    lead_id: int | str,
    stage: str,
    phone: str = "",
    email: str = "",
    fbclid: str = "",
    leadgen_id: str = "",
    value: float = 0.0,
    currency: str = "UZS",
    post_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Send CRM stage event to Meta CAPI when configured; fail-closed otherwise."""
    enabled_raw = (os.getenv("META_CAPI_ENABLED") or "").strip().lower()
    if enabled_raw in {"0", "false", "no", "off"}:
        return {"sent": False, "reason": "disabled"}

    pixel_id = (
        os.getenv("META_PIXEL_ID") or os.getenv("META_CAPI_DATASET_ID") or ""
    ).strip()
    token = (os.getenv("META_CAPI_ACCESS_TOKEN") or "").strip()
    if not pixel_id or not token:
        return {"sent": False, "reason": "not_configured"}

    payload = build_capi_payload(
        lead_id=lead_id,
        stage=stage,
        phone=phone,
        email=email,
        fbclid=fbclid,
        leadgen_id=leadgen_id,
        value=value,
        currency=currency,
        test_event_code=(
            os.getenv("META_TEST_EVENT_CODE")
            or os.getenv("META_CAPI_TEST_EVENT_CODE")
            or ""
        ).strip(),
    )
    if payload is None:
        return {"sent": False, "reason": "stage_skipped", "stage": stage}

    ver = (
        os.getenv("META_GRAPH_API_VERSION")
        or os.getenv("META_CAPI_GRAPH_VERSION")
        or "v21.0"
    ).strip() or "v21.0"
    url = f"https://graph.facebook.com/{ver}/{pixel_id}/events"
    sender = post_fn or requests.post
    resp = sender(url, params={"access_token": token}, json=payload, timeout=15)
    status = getattr(resp, "status_code", None)
    ok = status is not None and 200 <= int(status) < 300
    if not ok:
        logger.warning("[MetaCAPI] dispatch failed: lead=%s status=%s", lead_id, status)
    return {"sent": ok, "status_code": status, "event_name": payload["data"][0]["event_name"]}
