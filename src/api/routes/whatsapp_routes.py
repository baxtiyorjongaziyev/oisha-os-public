"""WhatsApp Cloud API webhook (Meta) -> amoCRM chat bridge."""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from src.services.core.crm.wa_amo_bridge import cloud_api

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])
logger = logging.getLogger(__name__)


@router.get("/webhook")
async def whatsapp_webhook_verify(request: Request):
    """Meta webhook verification handshake."""
    params = request.query_params
    mode = params.get("hub.mode", "")
    token = params.get("hub.verify_token", "")
    challenge = params.get("hub.challenge", "")
    expected = cloud_api.verify_token()
    if expected and mode == "subscribe" and token == expected:
        return PlainTextResponse(content=challenge)
    return PlainTextResponse(status_code=403, content="Verification token mismatch")


_MAX_BODY_BYTES = 1_000_000


@router.post("/webhook")
async def whatsapp_webhook(request: Request):
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > _MAX_BODY_BYTES:
        return PlainTextResponse(status_code=413, content="Payload too large")
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > _MAX_BODY_BYTES:
            return PlainTextResponse(status_code=413, content="Payload too large")
    raw = bytes(buf)
    if not cloud_api.verify_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
        return PlainTextResponse(status_code=403, content="Invalid signature")
    if not cloud_api.enabled():
        return {"status": "ignored"}
    try:
        body = json.loads(raw)
    except ValueError:
        return PlainTextResponse(status_code=400, content="Invalid JSON")

    from src.services.core.crm.tg_amo_bridge import runtime
    from src.services.core.crm.wa_amo_bridge import bridge

    # Processed inline (not a background task) so a failure returns non-2xx and
    # Meta retries; the store dedupes retries, and per-sender order is kept.
    try:
        amojo = await bridge.get_amojo()
        if amojo is None or not amojo.scope_id:
            logger.warning("[WA-AMO] amoJo channel not ready; asking Meta to retry")
            return PlainTextResponse(status_code=503, content="amoCRM channel not ready")
        _sent, failed = await bridge.handle_webhook(body, amojo, runtime.get_store())
    except Exception as exc:
        logger.error("[WA-AMO] webhook processing failed: %s", type(exc).__name__)
        return PlainTextResponse(status_code=500, content="processing failed")
    if failed:
        return PlainTextResponse(status_code=502, content="forward failed")
    return {"status": "ok"}
