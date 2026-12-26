"""AmoCRM integration + webhook routes."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as RequestError
from starlette.requests import ClientDisconnect

from src.api.rbac import Permission, require_permissions
from src.api.routes.state import api_state
from src.api.routes.amocrm_receipt import receipt_failure, record_delivery, recover_interrupted_delivery
from src.settings import settings

router = APIRouter(tags=["amocrm"])
logger = logging.getLogger(__name__)

_CALL_BACKFILL_LAST_STARTED_KEY = "amocrm_call_backfill:last_started_ts"
_CALL_BACKFILL_LAST_FINISHED_KEY = "amocrm_call_backfill:last_finished_ts"
_CALL_BACKFILL_LAST_RESULT_KEY = "amocrm_call_backfill:last_result"
_CALL_BACKFILL_LAST_ERROR_KEY = "amocrm_call_backfill:last_error"


def _get_cron_secret_value() -> str:
    from src.api_server import _secret_setting_text
    cron_secret = _secret_setting_text(getattr(settings, "AMOCRM_CRON_SECRET", None))
    if cron_secret:
        return cron_secret
    return (os.environ.get("OISHA_API_SECRET") or "").strip()


def _is_authorized_cron_request(request: Request) -> bool:
    secret = _get_cron_secret_value()
    if not secret:
        return False
    auth_header = request.headers.get("Authorization", "")
    return hmac.compare_digest(auth_header, f"Bearer {secret}")


def _get_amocrm_instance():
    from src.services.core.crm.amocrm_sync import AmoCRMSync
    from src.api_server import _setting_text, _secret_setting_text

    if api_state.amocrm_instance:
        return api_state.amocrm_instance

    api_state.amocrm_instance = AmoCRMSync(
        subdomain=_setting_text(settings.AMOCRM_SUBDOMAIN),
        client_id=_setting_text(settings.AMOCRM_CLIENT_ID),
        client_secret=_secret_setting_text(settings.AMOCRM_CLIENT_SECRET),
        redirect_url=_setting_text(settings.AMOCRM_REDIRECT_URL),
    )
    return api_state.amocrm_instance


async def _get_db_instance():
    if api_state.db_instance:
        return api_state.db_instance
    from src.database import Database
    api_state.db_instance = Database()
    await api_state.db_instance.init_instance()
    return api_state.db_instance


@router.post("/api/amocrm-refresh", dependencies=[require_permissions(Permission.SYSTEM_DEPLOY)])
async def refresh_amocrm_token(request: Request):
    auth_header = request.headers.get("Authorization")
    cron_secret = (
        settings.AMOCRM_CRON_SECRET.get_secret_value()
        if settings.AMOCRM_CRON_SECRET
        else None
    )
    if not cron_secret:
        return {"ok": False, "error": "CRON_SECRET not configured"}
    if not auth_header or auth_header != f"Bearer {cron_secret}":
        return {"ok": False, "error": "Unauthorized"}

    amocrm = _get_amocrm_instance()
    success = amocrm.refresh_token()
    if success:
        return {"ok": True, "expires_at": amocrm.token_data.get("expires_at", "unknown")}
    return {"ok": False, "error": amocrm.last_error or "Refresh failed"}


@router.post("/api/amocrm-call-analysis/run", dependencies=[require_permissions(Permission.CALL_WRITE)])
async def run_amocrm_call_analysis_job(
    request: Request,
    limit: Optional[int] = Query(None, ge=1, le=250),
    wait: bool = Query(False),
    force: bool = Query(False),
):
    if not _is_authorized_cron_request(request):
        return JSONResponse(status_code=401, content={"ok": False, "error": "Unauthorized"})

    runtime_db = api_state.db_instance or await _get_db_instance()

    if wait:
        if api_state._call_backfill_task and not api_state._call_backfill_task.done():
            return JSONResponse(status_code=409, content={"ok": False, "error": "already_running"})
        stats = await _run_amocrm_call_backfill(runtime_db, reason="manual_api_wait", limit=limit)
        return {"ok": bool(stats.get("ok")), "mode": "wait", "stats": stats}

    queued = await _schedule_amocrm_call_backfill(runtime_db, reason="manual_api", limit=limit, force=force)
    return {"ok": bool(queued.get("queued")), **queued}


@router.get("/api/amocrm-call-analysis/status", dependencies=[require_permissions(Permission.CALL_READ_ALL)])
async def get_amocrm_call_analysis_status(request: Request):
    if not _is_authorized_cron_request(request):
        return JSONResponse(status_code=401, content={"ok": False, "error": "Unauthorized"})
    runtime_db = api_state.db_instance or await _get_db_instance()
    return await _build_amocrm_call_analysis_status(runtime_db)


def _amocrm_webhook_secret_configured() -> Optional[str]:
    from src.api_server import _secret_setting_text
    secret = _secret_setting_text(getattr(settings, "AMOCRM_WEBHOOK_SECRET", None))
    return secret or None


def _is_authorized_amocrm_webhook(request: Request) -> bool:
    """Shared-secret check for the AmoCRM webhook.

    AmoCRM's own webhook subscriptions don't support custom signing, so the
    secret is passed as a query param on the subscribed URL (e.g.
    ``.../webhook/amocrm?token=<secret>``) — update the webhook URL in
    AmoCRM's settings once AMOCRM_WEBHOOK_SECRET is set.

    Fails open (with a loud log) when no secret is configured yet, so
    deploying this doesn't silently break the existing integration before
    the webhook URL is updated.
    """
    secret = _amocrm_webhook_secret_configured()
    if not secret:
        logger.warning(
            "[Webhook] AMOCRM_WEBHOOK_SECRET is not set — this endpoint accepts "
            "unauthenticated requests. Set AMOCRM_WEBHOOK_SECRET and add "
            "?token=<secret> to the AmoCRM webhook URL to close this gap."
        )
        return True
    token = request.query_params.get("token", "")
    return hmac.compare_digest(token, secret)


@router.post("/api/amocrm/tasks/webhook")
@router.post("/webhook/amocrm/tasks")
@router.post("/webhook/amocrm")
async def amocrm_webhook(request: Request):
    if not _is_authorized_amocrm_webhook(request):
        logger.warning("[Webhook] AmoCRM webhook rejected — invalid/missing token")
        return JSONResponse(status_code=401, content={"status": "error", "message": "Unauthorized"})
    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            data = await request.json()
        else:
            form_data = await request.form()
            data = dict(form_data)

        if not isinstance(data, dict) or not data:
            raise ValueError("Invalid webhook object")
    except ClientDisconnect as exc:
        recover_interrupted_delivery(bool(_amocrm_webhook_secret_configured()))
        return receipt_failure("read", exc)
    except (ValueError, RequestError) as exc:
        logger.warning("[Webhook] Invalid body: %s", type(exc).__name__)
        return JSONResponse(status_code=400, content={"status": "error", "message": "Invalid body"})
    except Exception as exc:
        return receipt_failure("read", exc)

    try:
        logger.info("[Webhook] AmoCRM event received: %d fields", len(data))
        await record_delivery(data, bool(_amocrm_webhook_secret_configured()))
        asyncio.create_task(_process_amocrm_event(data))
        return {"status": "ok", "message": "Event queued"}
    except Exception as exc:
        return receipt_failure("queue", exc)


async def _process_amocrm_event(data: Dict[str, Any]):
    try:
        # Check for task events in webhook payload
        from src.services.core.crm.amocrm_task_notifier import (
            AmoCrmTaskNotifier,
            parse_amocrm_task_webhook_data,
        )
        from src.context import app_ctx

        webhook_tasks = parse_amocrm_task_webhook_data(data)
        if webhook_tasks:
            runtime_db = api_state.db_instance or await _get_db_instance()
            amocrm = _get_amocrm_instance()
            bot_rt = getattr(app_ctx, "bot_runtime", None) or getattr(api_state, "bot_client", None)
            notifier = AmoCrmTaskNotifier(amocrm=amocrm, db=runtime_db, bot_runtime=bot_rt)
            for t in webhook_tasks:
                event_type = t.get("_event_type", "due")
                alert_type = "overdue" if event_type == "status" and t.get("status") == "overdue" else "due"
                await notifier.send_task_alert(t, alert_type=alert_type)

        amocrm = _get_amocrm_instance()
        runtime_db = api_state.db_instance or await _get_db_instance()

        lead_id = None
        for key, val in data.items():
            if "leads[" in key and "][id]" in key and not lead_id:
                try:
                    lead_id = int(val)
                except (ValueError, TypeError):
                    pass
            elif "notes[" in key and "][element_id]" in key and not lead_id:
                element_type = data.get(key.replace("][element_id]", "][element_type]"))
                if str(element_type) in {"2", "lead", "leads"}:
                    try:
                        lead_id = int(val)
                    except (ValueError, TypeError):
                        pass
                elif str(element_type) in {"1", "contact", "contacts"}:
                    try:
                        getter = getattr(amocrm, "get_contact_linked_leads", None)
                        if callable(getter):
                            linked = await getter(int(val)) if asyncio.iscoroutinefunction(getter) else getter(int(val))
                            if linked and isinstance(linked, list):
                                lead_id = int(linked[0].get("id"))
                    except Exception as exc:
                        logger.debug("[Webhook] Contact linked lead lookup skipped: %s", exc)
            elif "talks[" in key and "][lead_id]" in key and not lead_id:
                try:
                    lead_id = int(val)
                except (ValueError, TypeError):
                    pass

        if not lead_id:
            return

        lead_data = await amocrm.get_lead(int(lead_id))
        if not lead_data:
            return

        # Vilgood OS: Strict Pipeline Check
        try:
            from src.services.core.vilgood_engine import VilgoodEngine
            vilgood = VilgoodEngine(db=runtime_db, amocrm=amocrm)
            # Find status changes (assuming AmoCRM webhook payload has 'status_id')
            new_status = None
            old_status = None
            for key, val in data.items():
                if "leads[status][" in key and "[status_id]" in key:
                    new_status = int(val)
                elif "leads[status][" in key and "[old_status_id]" in key:
                    old_status = int(val)
            
            if new_status and old_status:
                is_valid = await vilgood.enforce_pipeline_rules(int(lead_id), old_status, new_status, lead_data)
                if not is_valid:
                    if getattr(api_state, "bot_client", None):
                        await api_state.bot_client.send_message(settings.OWNER_ID, f"⚠️ Vilgood Pipeline Violation!\nLead {lead_id} tried to move to status {new_status} without meeting conditions.")
                    elif getattr(api_state, "admin_bot", None):
                        await api_state.admin_bot.notify_lead(f"⚠️ Vilgood Pipeline Violation!\nLead {lead_id} tried to move to status {new_status} without meeting conditions.")
                    # Optionally, revert status here via amocrm.update_lead()

            # Sanity Publisher: Trigger if lead is marked as Won
            if new_status and new_status == getattr(settings, "AMOCRM_WON_STATUS_ID", 142) and getattr(settings, "ENABLE_SANITY_PUBLISHER", True):
                try:
                    from src.services.core.sanity_publisher import SanityPublisher
                    sanity = SanityPublisher(amocrm=amocrm)
                    # Run in background to avoid blocking webhook
                    asyncio.create_task(sanity.publish_case_from_amocrm(int(lead_id), lead_data))
                except Exception as pub_exc:
                    logger.error("[Webhook] Sanity Publisher trigger failed: %s", pub_exc, exc_info=True)

        except Exception as e:
            logger.error("[Webhook] Vilgood engine error: %s", e)

        # Duplicate-note guard: only the enrichment/call-analysis
        # side effects below are gated, so a status/Won-transition webhook that
        # arrives within the window right after an add/responsible_user webhook
        # for the same lead still runs pipeline enforcement and case publishing
        # above — it just skips re-adding the same CRM notes/notifications.
        # Keyed on (lead_id, new_status) so a status change that follows another
        # status change for the same lead within the window (e.g. a Won
        # transition right after a plain status update) is not swallowed by the
        # earlier transition's dedup window.
        from src.services.core.crm.amocrm_webhook_dedup import is_duplicate_lead_event
        if is_duplicate_lead_event(lead_id, datetime.now(timezone.utc).timestamp(), status_id=new_status):
            logger.info("[Webhook] Duplicate AmoCRM note/notification pass for lead %s, skipping", lead_id)
            return

        phone = await asyncio.to_thread(amocrm.get_lead_phone, int(lead_id))

        if getattr(settings, "ENABLE_AMOCRM_LEAD_ENRICHMENT", True):
            try:
                from src.services.core.crm.amocrm_lead_enrichment import AmoCRMLeadEnricher
                enricher = AmoCRMLeadEnricher(amocrm=amocrm, db=runtime_db, user_client=api_state.user_client)
                enrichment_result = await enricher.enrich_lead(lead_id=int(lead_id), lead_data=lead_data, phone=phone)
                logger.info("[Webhook] AmoCRM enrichment result: %s", enrichment_result.to_dict())
            except Exception as enrich_exc:
                logger.error("[Webhook] AmoCRM enrichment failed for lead %s: %s", lead_id, enrich_exc, exc_info=True)

        if getattr(settings, "ENABLE_AMOCRM_CALL_ANALYSIS", True) and getattr(settings, "AMOCRM_CALL_ANALYSIS_ON_WEBHOOK", True):
            try:
                from src.services.core.call_analyzer import CallAnalyzer
                call_analyzer = CallAnalyzer(amocrm=amocrm, db=runtime_db)
                calls_processed = await call_analyzer.process_call_recordings_for_lead(
                    lead_id=int(lead_id), caller_phone=phone or "",
                    responsible_user_id=lead_data.get("responsible_user_id"),
                    min_call_duration_seconds=settings.AMOCRM_CALL_ANALYSIS_MIN_DURATION_SECONDS,
                )
                logger.info("[Webhook] AmoCRM call analysis result: lead_id=%s processed=%s", lead_id, calls_processed)
            except Exception as call_exc:
                logger.error("[Webhook] AmoCRM call analysis failed for lead %s: %s", lead_id, call_exc, exc_info=True)

    except Exception as exc:
        logger.error("[Webhook] process_amocrm_event failed: %s", exc, exc_info=True)


async def _run_amocrm_call_backfill(runtime_db, *, reason: str = "unknown", limit: int = None):
    from src.api_server import _get_call_backfill_limit
    limit = _get_call_backfill_limit(limit)
    started_at = datetime.now(timezone.utc)
    api_state._call_backfill_last_status = {"started_at": started_at.isoformat(), "reason": reason, "limit": limit}

    try:
        amocrm = _get_amocrm_instance()
        from src.services.core.call_analyzer import CallAnalyzer
        analyzer = CallAnalyzer(amocrm=amocrm, db=runtime_db)
        result = await analyzer.backfill_call_recordings(limit=limit)

        finished_at = datetime.now(timezone.utc)
        api_state._call_backfill_last_status = {
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "duration_sec": round((finished_at - started_at).total_seconds(), 1),
            "reason": reason,
            "limit": limit,
            **result,
        }
        return api_state._call_backfill_last_status
    except Exception as exc:
        logger.error("Exception handled in %s", __name__, exc_info=True)
        finished_at = datetime.now(timezone.utc)
        api_state._call_backfill_last_status = {
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "error": str(exc),
            "reason": reason,
        }
        return api_state._call_backfill_last_status


async def _schedule_amocrm_call_backfill(runtime_db, *, reason: str = "unknown", limit: int = None, force: bool = False):
    if api_state._call_backfill_task and not api_state._call_backfill_task.done():
        if not force:
            return {"queued": False, "reason": "already_running"}

    api_state._call_backfill_task = asyncio.create_task(
        _run_amocrm_call_backfill(runtime_db, reason=reason, limit=limit)
    )
    return {"queued": True, "reason": reason}


async def _build_amocrm_call_analysis_status(runtime_db) -> dict:
    from src.api_server import _timestamp_to_iso

    last_started_raw = None
    last_finished_raw = None
    last_error = ""
    last_result_raw = ""

    if runtime_db:
        try:
            conn = await runtime_db.get_connection()
            r = conn.execute("SELECT value FROM kv_store WHERE key = ?", (_CALL_BACKFILL_LAST_STARTED_KEY,))
            if hasattr(r, "__await__"):
                r = await r
            row = r.fetchone() if hasattr(r, "fetchone") else None
            if row:
                last_started_raw = row[0] if isinstance(row, (tuple, list)) else row.get("value")
        except Exception as exc:
            logger.debug("[amocrm-backfill] get state failed: %s", exc)

    return {
        "last_started_at": _timestamp_to_iso(last_started_raw),
        "last_finished_at": _timestamp_to_iso(last_finished_raw),
        "last_error": last_error,
        "running": bool(api_state._call_backfill_task and not api_state._call_backfill_task.done()),
    }

from src.api.routes.fireflies_integration import router as _fireflies_router, fireflies_webhook_endpoint  # noqa: F401

router.include_router(_fireflies_router)

