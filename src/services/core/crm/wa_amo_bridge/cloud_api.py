"""Official WhatsApp Cloud API (Meta Graph) helpers: config, webhook signature, send."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Optional

import httpx

logger = logging.getLogger("WaAmoBridge.cloud")

GRAPH_BASE = "https://graph.facebook.com/v21.0"
CONVERSATION_PREFIX = "wa:"

# amoJo media type -> WhatsApp message type
_MEDIA_MAP = {"picture": "image", "video": "video", "voice": "audio", "audio": "audio", "file": "document"}
CAPTION_LIMIT = 1024


def _secret(value) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value or "").strip()


def enabled() -> bool:
    return os.getenv("WA_AMO_BRIDGE_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def phone_number_id() -> str:
    return os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()


def access_token() -> str:
    return os.getenv("WHATSAPP_ACCESS_TOKEN", "").strip()


def verify_token() -> str:
    explicit = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
    if explicit:
        return explicit
    from src.settings import settings

    return os.getenv("META_VERIFY_TOKEN", "").strip() or _secret(getattr(settings, "META_VERIFY_TOKEN", None))


def app_secret() -> str:
    from src.settings import settings

    return os.getenv("META_APP_SECRET", "").strip() or _secret(getattr(settings, "META_APP_SECRET", None))


def verify_signature(body: bytes, header: str) -> bool:
    """Check Meta's X-Hub-Signature-256 header. Fails closed when the app secret is unset."""
    secret = app_secret()
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


def conversation_id(wa_id: str) -> str:
    return f"{CONVERSATION_PREFIX}{wa_id}"


def wa_id_from_conversation(value: str) -> Optional[str]:
    """'wa:4479...' -> '4479...'; None for anything that is not a WhatsApp conversation."""
    if not value.startswith(CONVERSATION_PREFIX):
        return None
    digits = value[len(CONVERSATION_PREFIX):]
    return digits if digits.isdigit() and 6 <= len(digits) <= 15 else None


def build_payload(to: str, text: str, media: Optional[dict] = None) -> dict:
    payload: dict = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}
    if media is None:
        payload.update({"type": "text", "text": {"body": text, "preview_url": True}})
        return payload
    wa_type = _MEDIA_MAP.get(media.get("type", ""), "document")
    body: dict = {"link": media["url"]}
    if text and wa_type != "audio" and len(text) <= CAPTION_LIMIT:
        body["caption"] = text
    if wa_type == "document" and media.get("name"):
        body["filename"] = media["name"]
    payload.update({"type": wa_type, wa_type: body})
    return payload


def text_needs_separate_message(text: str, media: Optional[dict]) -> bool:
    """True when the text can not ride along as the media caption."""
    if not text or media is None:
        return False
    return _MEDIA_MAP.get(media.get("type", ""), "document") == "audio" or len(text) > CAPTION_LIMIT


async def send(to: str, text: str, media: Optional[dict] = None) -> tuple[Optional[str], str]:
    """Send one message. Returns (wamid, error). Free-form text only works inside
    WhatsApp's 24h customer-service window; outside it Meta returns code 131047."""
    pid, token = phone_number_id(), access_token()
    if not (pid and token):
        return None, "whatsapp_not_configured"
    try:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.post(
                f"{GRAPH_BASE}/{pid}/messages",
                json=build_payload(to, text, media),
                headers={"Authorization": f"Bearer {token}"},
            )
        data = resp.json() if resp.content else {}
    except (httpx.HTTPError, ValueError) as exc:
        logger.error("[WA-AMO] send failed: %s", type(exc).__name__)
        return None, type(exc).__name__
    if resp.status_code >= 400:
        err = (data or {}).get("error") or {}
        code = err.get("code", resp.status_code)
        logger.error("[WA-AMO] send HTTP %s code=%s", resp.status_code, code)
        if code == 131047:
            return None, "24 soatlik oyna yopilgan: mijoz avval yozishi yoki shablon kerak"
        return None, f"whatsapp_error_{code}"
    messages = (data or {}).get("messages") or [{}]
    return messages[0].get("id"), ""
