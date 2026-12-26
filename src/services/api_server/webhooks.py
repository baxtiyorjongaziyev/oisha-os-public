"""
Webhook endpoints for AmoCRM and Telegram in Oisha-OS API.
"""
import asyncio
import hmac
import logging
import os
from typing import Any, Dict, Optional
from fastapi import APIRouter, Request, HTTPException, Query, BackgroundTasks
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address

from src.context import app_ctx
from src.database import get_db
from src.settings import settings
from src.services.api_server.helpers import (
    _get_amocrm_instance,
    _get_db_instance,
    _secret_setting_text,
)
from src.services.api_server.userbot import _business_message_skip_reason
from src.services.call_analytics import missed_call_responder
from src.services.core.leads import call_tracking

logger = logging.getLogger(__name__)
router = APIRouter(tags=["webhooks"])
limiter = Limiter(key_func=get_remote_address)


async def _note_outgoing_for_handoff(message: Dict[str, Any]) -> None:
    """Egasi akkauntidan mijozga ketgan xabar: sotuvchi navbati/murabbiylik holatini yangilash."""
    try:
        from src.services.core.business_reply import handoff

        if message.get("sender_business_bot"):
            return  # Oishaning oʻz javobi, sotuvchi yoki egasi yozgani emas
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id:
            await handoff.on_outgoing_message(int(chat_id))
    except Exception:
        logger.debug("[BIZ-HANDOFF] chiquvchi xabar belgilanmadi", exc_info=True)


async def process_telegram_ai_update(update: Dict[str, Any]):
    """Central dispatcher for Bot API 9.x–10.5 AI updates."""
    from src.services.core.telegram.ai_features.workflows import handle_botnews_service_update
    from src.services.core.telegram.telegram_ai_features import (
        TelegramBotAPI10Client,
        build_text_article_result,
        classify_update as classify_bot_api_update,
        extract_guest_message_context,
    )

    update_type = classify_bot_api_update(update)
    logger.info("[TG-AI] update_type=%s", update_type)
    from src.services.core.crm.seller_chats import intake as seller_chats

    # Sotuvchi yoki begona akkaunt ulanishi egasining javob oqimiga hech qachon tushmaydi.
    seller_result = await seller_chats.handle(update_type, update)
    if seller_result is not None:
        return seller_result
    token = os.environ.get("BOT_TOKEN") or (settings.BOT_TOKEN.get_secret_value() if settings.BOT_TOKEN else "")
    runtime_db = None
    if "checklist_tasks_done" in str(update):
        try:
            db_candidate = _get_db_instance()
            runtime_db = await db_candidate if asyncio.iscoroutine(db_candidate) else db_candidate
        except Exception:
            runtime_db = None
    service_res = await handle_botnews_service_update(update, token=token, db=runtime_db)
    if service_res is not None:
        return service_res

    if update_type == "guest_message":
        guest_ctx = extract_guest_message_context(update)
        if not guest_ctx:
            return {"handled": False, "reason": "no_guest_context"}

        token = os.environ.get("BOT_TOKEN") or (settings.BOT_TOKEN.get_secret_value() if settings.BOT_TOKEN else "")
        response_text = ""
        try:
            from src.openclaw_bridge import handle_openclaw_message
            response_text = await handle_openclaw_message(
                text=guest_ctx.guest_text,
                sender=guest_ctx.caller_user,
                sender_id=str(guest_ctx.caller_user),
                channel="telegram_business",
                persona="oisha",
            )
        except Exception as exc:
            logger.error("[TG-AI] Agent error: %s", exc)

        if not response_text:
            response_text = "Oisha savolni qabul qildi, lekin hozir aniq javob shakllanmadi."

        result = build_text_article_result(
            response_text,
            title="Oisha javobi",
            description="Jon Branding AI agent javobi",
        )
        client = TelegramBotAPI10Client(token)
        sent = await client.answer_guest_query(guest_ctx.guest_query_id, result)
        return {"ok": True, "handled": True, "update_type": "guest_message", "sent_guest_message": sent}

    if update_type == "business_connection":
        from src.api.routes.state import api_state

        connection = update.get("business_connection") or {}
        connection_id = str(connection.get("id") or "")
        if not connection_id:
            return {"handled": False, "reason": "no_connection_id"}
        if connection.get("is_enabled", True):
            api_state.business_connections[connection_id] = connection
        else:
            api_state.business_connections.pop(connection_id, None)
        return {"ok": True, "handled": True, "update_type": "business_connection"}

    if update_type == "business_message":
        from src.services.core.business_reply import handle_business_message, record_business_message

        message = update.get("business_message") or {}
        skip_reason = _business_message_skip_reason(message)
        if skip_reason == "business_owner":
            record_business_message(message, owner=True)
            await _note_outgoing_for_handoff(message)
        if skip_reason:
            return {"handled": False, "reason": skip_reason}

        connection_id = str(message.get("business_connection_id") or "")
        chat_id = (message.get("chat") or {}).get("id")
        text_content = str(message.get("text") or message.get("caption") or "").strip()
        from src.services.core.business_reply.media import kind

        if not (connection_id and chat_id and (text_content or kind(message))):
            return {"handled": False, "reason": "incomplete_business_message"}
        return await handle_business_message(message)

    if update_type in ("widget_query", "shared_widget_query"):
        from src.services.core.telegram.widgets.runtime import get_widget_router

        result = await get_widget_router().handle_update(update)
        return {"ok": True, "update_type": update_type, **result}

    cb_query = update.get("callback_query")
    if isinstance(cb_query, dict) and str(cb_query.get("data") or "").startswith("bizdraft:"):
        from src.services.core.business_reply import execute_draft_action

        parts = str(cb_query.get("data") or "").split(":", 2)
        if len(parts) == 3:
            actor_id = int((cb_query.get("from") or {}).get("id") or 0)
            client = TelegramBotAPI10Client(token)
            res = await execute_draft_action(parts[1], parts[2], actor_id, client=client)
            await client.call("answerCallbackQuery", {"callback_query_id": cb_query.get("id"), "text": res.get("message", "")})
            return {"ok": True, "handled": True, "update_type": "callback_query", **res}

    return {"handled": False, "reason": f"unhandled_update_type:{update_type}"}


@router.post("/webhook/telegram-ai")
@limiter.limit("60/minute")
async def telegram_ai_webhook(request: Request):
    """HTTPS ingress for Bot API 10.0 AI updates."""
    expected_secret = _secret_setting_text(settings.TELEGRAM_WEBHOOK_SECRET)
    received_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not expected_secret:
        raise HTTPException(status_code=503, detail="TELEGRAM_WEBHOOK_SECRET is required")
    if not hmac.compare_digest(expected_secret, received_secret):
        raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret")

    update = await request.json()
    if not isinstance(update, dict):
        raise HTTPException(status_code=400, detail="Invalid Telegram update payload")
    return await process_telegram_ai_update(update)


@router.post("/webhook/telegram")
@limiter.limit("60/minute")
async def telegram_webhook(request: Request):
    """Legacy webhook alias."""
    return await telegram_ai_webhook(request)


# =====================================================================
# AmoCRM Chat Integration (Wazzup Alternative)
# =====================================================================

@router.post("/webhook/amocrm_chat")
@limiter.limit("60/minute")
async def amocrm_chat_webhook(request: Request):
    """Retired unsigned alias; the canonical amoJo route verifies HMAC."""
    return JSONResponse(
        status_code=410,
        content={"status": "retired", "endpoint": "/webhook/amocrm/chats"},
    )


@router.post("/webhook/amocrm_lead_created")
@limiter.limit("60/minute")
async def amocrm_lead_created_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    secret: Optional[str] = Query(default=None),
):
    """Receive lead[add] webhooks from AmoCRM to trigger Voice Agent (requires AMOCRM_WEBHOOK_SECRET)."""
    if not settings.ENABLE_VOICE_AGENT:
        return JSONResponse(status_code=404, content={"status": "disabled"})

    expected_secret = settings.AMOCRM_WEBHOOK_SECRET.get_secret_value() if settings.AMOCRM_WEBHOOK_SECRET else ""
    if not expected_secret or not secret or not hmac.compare_digest(secret.encode("utf-8"), expected_secret.encode("utf-8")):
        return JSONResponse(status_code=401, content={"status": "unauthorized"})

    try:
        form_data = await request.form()
        lead_id = form_data.get("leads[add][0][id]")
        if not lead_id:
            return JSONResponse(status_code=400, content={"status": "ignored", "message": "Not a lead addition"})

        idempotency_key = f"voice_call_triggered:{lead_id}"
        db = get_db()
        if await db.kv.get_state(idempotency_key):
            return JSONResponse(content={"status": "ignored", "message": "Already processed"})

        lead_name = form_data.get("leads[add][0][name]", f"Lead {lead_id}")
        phone_number = None
        for key, value in form_data.items():
            if "custom_fields" in key and "values" in key and "value" in key:
                if str(value).replace("+", "").isdigit() and len(str(value)) > 8:
                    phone_number = str(value)
                    break

        if not phone_number:
            await db.kv.set_state(idempotency_key, True)
            return JSONResponse(content={"status": "ignored", "message": "No phone number found"})

        await db.kv.set_state(idempotency_key, True)
        approval_key = f"voice_call_pending:{lead_id}"
        await db.kv.set_state(approval_key, {
            "lead_id": lead_id,
            "lead_name": lead_name,
            "phone_number": phone_number,
        })

        owner_id = int(getattr(settings, "OWNER_ID", 0) or 0)
        if owner_id:
            if app_ctx.outgoing_messages is None:
                app_ctx.outgoing_messages = asyncio.Queue()
            await app_ctx.outgoing_messages.put({
                "chat_id": owner_id,
                "text": (
                    f"🎙 Voice Agent tasdiq soʻraladi\n\n"
                    f"Lead: {lead_name} (ID: {lead_id})\n"
                    f"Telefon: {phone_number}\n\n"
                    f"Tasdiqlash uchun: /voice_approve {lead_id}\n"
                    f"Rad etish uchun: /voice_reject {lead_id}"
                ),
            })

        return JSONResponse(content={"status": "pending_approval", "message": "Awaiting owner approval"})
    except Exception as e:
        logger.error(f"AmoCRM Lead Created Webhook error: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"status": "error", "message": "Internal server error"})


async def approve_voice_call(lead_id: str) -> bool:
    """Owner tasdiqlagach chaqiriladi (masalan /voice_approve buyrugʻidan)."""
    if not settings.ENABLE_VOICE_AGENT:
        return False
    from src.services.core.voice_agent import trigger_voice_agent
    db = get_db()
    approval_key = f"voice_call_pending:{lead_id}"
    pending = await db.kv.get_state(approval_key)
    if not pending:
        return False
    await db.kv.set_state(approval_key, None)
    await trigger_voice_agent(
        lead_name=pending["lead_name"],
        phone_number=pending["phone_number"],
        context=f"AmoCRM Lead ID: {lead_id} (owner-approved)",
    )
    return True


async def reject_voice_call(lead_id: str) -> bool:
    """Owner rad etganda chaqiriladi. Pending yozuvni tozalaydi."""
    db = get_db()
    approval_key = f"voice_call_pending:{lead_id}"
    pending = await db.kv.get_state(approval_key)
    if not pending:
        return False
    await db.kv.set_state(approval_key, None)
    return True


async def _resolve_lead_id_for_note(note_data: Dict[str, Any], amocrm: Any) -> Optional[int]:
    """Qoʻngʻiroq izohidan tegishli AmoCRM lid ID sini aniqlash."""
    el_id = note_data.get("element_id")
    el_type = str(note_data.get("element_type") or "").lower()
    if el_type in {"2", "lead", "leads", ""}:
        try:
            return int(el_id) if el_id else None
        except (ValueError, TypeError):
            return None
    if el_type in {"1", "contact", "contacts"} and amocrm:
        phone = str(note_data.get("phone") or "").strip()
        if phone:
            try:
                active_lead = await asyncio.to_thread(amocrm.find_active_lead_by_phone, phone)
                if active_lead and active_lead.get("id"):
                    return int(active_lead["id"])
            except Exception as exc:
                logger.debug("[WEBHOOK] Phone lead lookup failed: %s", exc)
        if el_id:
            try:
                getter = getattr(amocrm, "get_contact_linked_leads", None)
                if callable(getter):
                    linked = await getter(int(el_id)) if asyncio.iscoroutinefunction(getter) else getter(int(el_id))
                    if linked and isinstance(linked, list):
                        return int(linked[0].get("id"))
            except Exception as exc:
                logger.debug("[WEBHOOK] Contact linked lead lookup failed: %s", exc)
    return None


@router.post("/webhook/amocrm_notes")
@limiter.limit("60/minute")
async def amocrm_notes_webhook(request: Request):
    """Receive note[add] webhooks from AmoCRM to send Telegram messages natively and trigger call analysis."""
    from src.api.routes.amocrm_integration import _is_authorized_amocrm_webhook
    if not _is_authorized_amocrm_webhook(request):
        logger.warning("[AMOCRM NOTES WEBHOOK] Rejected — invalid/missing token")
        return JSONResponse(status_code=401, content={"status": "error", "message": "Unauthorized"})
    try:
        form = await request.form()
        notes = {}
        for key, value in form.multi_items():
            if key.startswith("notes[add]["):
                parts = key.replace("notes[add][", "").split("][")
                if len(parts) >= 2:
                    idx, field = parts[0], parts[-1].rstrip("]")
                    notes.setdefault(idx, {})[field] = value
        for idx, note_data in notes.items():
            text = note_data.get("text", "")
            lead_id_str = note_data.get("element_id")
            note_type = str(note_data.get("note_type") or "").lower()
            if text.lower().startswith("tg:") and lead_id_str:
                clean_text, lead_id = text[3:].strip(), int(lead_id_str)
                from src.services.core.crm.amocrm_sync import AmoCRMSync
                phone = AmoCRMSync().get_lead_phone(lead_id)
                if phone:
                    if app_ctx.outgoing_messages is None:
                        app_ctx.outgoing_messages = asyncio.Queue()
                    await app_ctx.outgoing_messages.put({
                        "chat_id": phone,
                        "text": clean_text
                    })
                    logger.info(f"[NATIVE AMOCRM CHAT] Sent to {phone}: {clean_text}")

            # Javobsiz kiruvchi qoʻngʻiroq → Telegram alert + qayta qoʻngʻiroq vazifasi
            if missed_call_responder.get_mode() != "off" and missed_call_responder.is_missed_inbound(note_data):
                asyncio.create_task(
                    missed_call_responder.handle_missed_call_note(note_data, amocrm=_get_amocrm_instance())
                )

            # Call tracking: kiruvchi qoʻngʻiroq qaysi kanal raqamiga kelgani → lid izohi
            if call_tracking.is_enabled():
                asyncio.create_task(
                    call_tracking.attribute_inbound_call(note_data, amocrm=_get_amocrm_instance())
                )

            # Yangi qoʻngʻiroq (Moizvonki 10/11 yoki audio yozuv) → darhol real-time tahlil
            is_call = (
                note_type in {"10", "11", "call_in", "call_out", "call", "service_message"}
                or bool(note_data.get("link") or note_data.get("recording") or note_data.get("duration"))
                or "http" in text
            )
            if is_call:
                amocrm_inst = _get_amocrm_instance()
                resolved_lead_id = await _resolve_lead_id_for_note(note_data, amocrm_inst)
                if resolved_lead_id:
                    try:
                        from src.services.core.call_analyzer import CallAnalyzer
                        runtime_db = await _get_db_instance()
                        analyzer = CallAnalyzer(amocrm=amocrm_inst, db=runtime_db)
                        asyncio.create_task(
                            analyzer.process_call_recordings_for_lead(
                                lead_id=resolved_lead_id,
                                min_call_duration_seconds=getattr(settings, "AMOCRM_CALL_ANALYSIS_MIN_DURATION_SECONDS", 10),
                                call_notes_override=[note_data],
                            )
                        )
                    except Exception as call_exc:
                        logger.warning("[AMOCRM NOTES WEBHOOK] Real-time call analysis queue failed: %s", call_exc)
                    
        return {"status": "ok"}
    except Exception as e:
        logger.error(f"[AMOCRM NOTES WEBHOOK ERROR] {e}")
        return {"status": "error"}
