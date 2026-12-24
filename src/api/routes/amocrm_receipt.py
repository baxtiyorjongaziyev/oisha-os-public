"""Short receipt work for the authenticated amoCRM webhook."""
import asyncio
import logging

from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)
_MAX_REFUSALS = 3
_refused = 0  # ketma-ket saqlanmagan suhbat xabarlari


async def _keep_talk(data):
    """Oisha javobi uchun suhbat nusxasi. Baza qisqa band boʻlsa, hodisa rad etiladi va qayta keladi. Uch marta
    ketma-ket saqlanmasa, nusxasiz oʻtkaziladi: bitim, vazifa va qoʻngʻiroq hodisalari uning ortida kutib qolmasin."""
    global _refused
    from src.services.core.instagram import crm_inbox

    try:
        await asyncio.to_thread(crm_inbox.record, data)
    except Exception as exc:
        _refused += 1
        if _refused <= _MAX_REFUSALS:
            raise
        logger.error("[Webhook] Instagram talk not stored: %s", type(exc).__name__)
    else:
        _refused = 0


async def record_delivery(data, trusted):
    if trusted and any(k.partition("[")[0] in {"message", "outgoing_message"} for k in data):
        from src.services.core.instagram import direct_events, dm_policy

        if direct_events.enabled():
            await asyncio.to_thread(direct_events.record_crm, data)
        if dm_policy.crm_reply_mode():
            await _keep_talk(data)
    try:
        from src.services.core.crm.parallel import runtime as parallel_crm
        parallel_crm.nudge(data)
    except Exception as exc:  # noqa: BLE001 - do not expose webhook payloads
        logger.debug("[Webhook] CRM mirror nudge skipped: %s", type(exc).__name__)


def recover_interrupted_delivery(trusted):
    # The route already checked authorization. Exclude legacy unsigned traffic.
    try:
        if trusted:
            from src.services.core.crm.parallel.runtime import wake_after_disconnect
            if wake_after_disconnect():
                logger.info("[Webhook] Mirror wake after disconnect")
    except Exception as exc:  # noqa: BLE001 - do not expose webhook payloads
        logger.warning("[Webhook] Recovery wake failed: %s", type(exc).__name__)


def receipt_failure(stage, exc):
    # No event was accepted. Never log request data or exception messages.
    logger.error("[Webhook] Receipt failed at %s: %s", stage, type(exc).__name__)
    return JSONResponse(
        status_code=503, content={"status": "error", "message": "Webhook processing failed"},
    )
