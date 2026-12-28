"""
Client dashboard view, background audit, and server runner.
"""
import asyncio
import logging
import os
import time
import uvicorn
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from src.api.routes.state import api_state
from src.services.api_server.helpers import (
    _get_call_backfill_interval_seconds,
    _get_call_backfill_limit,
    _parse_state_json,
    _timestamp_to_iso,
)
from src.api.routes.amocrm_integration import (
    _run_amocrm_call_backfill,
    _CALL_BACKFILL_LAST_STARTED_KEY,
    _CALL_BACKFILL_LAST_FINISHED_KEY,
    _CALL_BACKFILL_LAST_RESULT_KEY,
    _CALL_BACKFILL_LAST_ERROR_KEY,
)
from src.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["dashboard"])


@router.get("/capi")
async def capi_quick_redirect():
    return RedirectResponse(url="/api/marketing/capi/console")


@router.get("/sotuv")
@router.get("/sotuv/")
@router.get("/crm")
@router.get("/crm/")
@router.get("/dialer")
@router.get("/dialer/")
@router.get("/api/simple-crm/")
async def old_crm_pages():
    """Saved links to the removed CRM pages open the sales board, which handles its own login."""
    from src.api.crm.navigation import BOARD
    return RedirectResponse(url=BOARD, headers={"Cache-Control": "no-store"})


@router.get("/")
async def client_dashboard(request: Request):
    """Serve the Client Dashboard (MVP)."""
    # crm.* is the short address of the sales board; the board handles its own login.
    if (request.url.hostname or "").startswith("crm."):
        from src.api.crm.navigation import BOARD
        return RedirectResponse(url=BOARD, headers={"Cache-Control": "no-store"})
    # Simple check for JWT token in cookies
    token = request.cookies.get("oisha_token")
    if not token:
        return RedirectResponse(url="/api/auth/telegram/login")

    from src.api import auth_service
    raw_secret = os.environ.get("JWT_SECRET") or getattr(settings, "JWT_SECRET", "")
    jwt_secret = str(
        getattr(raw_secret, "get_secret_value", lambda: raw_secret)()
        if hasattr(raw_secret, "get_secret_value")
        else raw_secret or ""
    ).strip()
    if not jwt_secret or len(jwt_secret.encode("utf-8")) < 32:
        return RedirectResponse(url="/api/auth/telegram/login")
    payload = auth_service.decode_session_jwt(token, jwt_secret)
    if payload is None:
        # Invalid or expired token
        return RedirectResponse(url="/api/auth/telegram/login")
    user_id = payload.get("sub")
    first_name = payload.get("first_name", "Foydalanuvchi")
    role = payload.get("role", "client")
    if role == "seller":
        return RedirectResponse(url="/api/seller-panel/")

    from src.services.api_server.dashboard_view import render_client_dashboard_html

    return HTMLResponse(content=render_client_dashboard_html(first_name, role))

async def background_crm_audit_task():
    """No-op placeholder.

    The CRM audit implementation this task depended on
    (src.services.debug.crm_audit.AmoCRMAudit) does not exist in this
    codebase, so every iteration failed ImportError and slept. Kept as a
    scheduled no-op until a real, production-owned auditor replaces it.
    """
    while True:
        await asyncio.sleep(900)

async def _schedule_amocrm_call_backfill(
    db, *, reason: str = "unknown", limit: int = None, force: bool = False
):
    if api_state._call_backfill_task and not api_state._call_backfill_task.done():
        if not force:
            return {"queued": False, "reason": "already_running"}

    if not force and db:
        try:
            last_started_raw = await db.get_state(_CALL_BACKFILL_LAST_STARTED_KEY)
            if last_started_raw:
                elapsed = time.time() - float(last_started_raw)
                interval = _get_call_backfill_interval_seconds()
                if elapsed < interval:
                    return {
                        "queued": False,
                        "reason": "throttled",
                        "retry_after_seconds": int(interval - elapsed),
                    }
        except Exception as exc:
            logger.debug("[backfill] throttle check failed: %s", exc)

    limit = _get_call_backfill_limit(limit)
    if db:
        try:
            await db.set_state(_CALL_BACKFILL_LAST_STARTED_KEY, str(time.time()))
        except Exception as exc:
            logger.debug("[backfill] failed to set start state: %s", exc)
    
    import sys
    api_srv = sys.modules.get("src.api_server")
    runner = getattr(api_srv, "_run_amocrm_call_backfill", _run_amocrm_call_backfill) if api_srv else _run_amocrm_call_backfill

    api_state._call_backfill_task = asyncio.create_task(
        runner(db, reason=reason, limit=limit)
    )
    return {"queued": True, "reason": reason, "limit": limit}


async def _build_amocrm_call_analysis_status(db) -> dict:
    last_started_raw = None
    last_finished_raw = None
    last_result_raw = ""
    last_error = ""

    if db:
        try:
            last_started_raw = await db.get_state(_CALL_BACKFILL_LAST_STARTED_KEY)
        except Exception as exc:
            logger.debug("[backfill] get state started failed: %s", exc)
        try:
            last_finished_raw = await db.get_state(_CALL_BACKFILL_LAST_FINISHED_KEY)
        except Exception as exc:
            logger.debug("[backfill] get state finished failed: %s", exc)
        try:
            last_result_raw = await db.get_state(_CALL_BACKFILL_LAST_RESULT_KEY) or ""
        except Exception as exc:
            logger.debug("[backfill] get state result failed: %s", exc)
        try:
            last_error = await db.get_state(_CALL_BACKFILL_LAST_ERROR_KEY) or ""
        except Exception as exc:
            logger.debug("[backfill] get state error failed: %s", exc)

    # Memory fallback
    from src.api.routes.state import api_state as _api_state
    mem = api_state._call_backfill_last_status or {}
    if not mem:
        mem = getattr(_api_state, "api_state._call_backfill_last_status", {}) or {}
    if not last_started_raw and mem.get("started_at"):
        last_started_raw = mem["started_at"]
    if not last_finished_raw and mem.get("finished_at"):
        last_finished_raw = mem["finished_at"]
    if not last_result_raw and mem.get("result"):
        last_result_raw = mem["result"]
    if not last_error and mem.get("error"):
        last_error = mem["error"]

    if isinstance(last_result_raw, dict):
        last_result = last_result_raw
    elif last_result_raw:
        last_result = _parse_state_json(last_result_raw)
    else:
        last_result = {}

    # Totals
    totals = {}
    if db:
        try:
            conn = await db.get_connection()
            r = conn.execute(
                "SELECT COUNT(*) as total, "
                "SUM(CASE WHEN source='amocrm' THEN 1 ELSE 0 END) as amocrm, "
                "SUM(CASE WHEN recommended_tasks IS NOT NULL AND recommended_tasks != '[]' THEN 1 ELSE 0 END) as tasks "
                "FROM call_analyses"
            )
            if hasattr(r, "__await__"):
                r = await r
            row = r.fetchone() if hasattr(r, "fetchone") else None
            if row and hasattr(row, "__await__"):
                row = await row
            if row:
                if isinstance(row, dict):
                    totals = {
                        "total_analyses": row.get("total_analyses") or row.get("total", 0),
                        "amocrm_analyses": row.get("amocrm_analyses") or row.get("amocrm", 0),
                        "tasks_created": row.get("tasks_created") or row.get("tasks", 0),
                    }
                else:
                    totals = {
                        "total_analyses": row[0] if len(row) > 0 else 0,
                        "amocrm_analyses": row[1] if len(row) > 1 else 0,
                        "tasks_created": row[2] if len(row) > 2 else 0,
                    }
        except Exception as exc:
            logger.debug("[backfill] totals query failed: %s", exc)

    running = bool(api_state._call_backfill_task and not api_state._call_backfill_task.done())
    last_run = {}
    if last_started_raw or last_finished_raw:
        last_run["started_at"] = last_started_raw if isinstance(last_started_raw, str) and "T" in str(last_started_raw) else _timestamp_to_iso(last_started_raw)
        last_run["finished_at"] = last_finished_raw if isinstance(last_finished_raw, str) and "T" in str(last_finished_raw) else _timestamp_to_iso(last_finished_raw)
        if last_result:
            last_run["result"] = last_result
        if last_error:
            last_run["error"] = last_error

    return {
        "ok": not bool(last_error),
        "running": running,
        "last_run": last_run,
        "totals": totals,
    }


# Backward-compat re-exports: these symbols are pulled back into the
# api_server namespace for legacy callers that do `from src.api_server import X`.
# They are INTENTIONALLY at module end â€” the router modules import from here, so
# importing them earlier would create circular imports. Do not move to the top.
from src.api.routes.chat_widget import (  # noqa: F401
    lookup_user_by_phone,
    get_chat_history,
    send_chat_message,
    SendMessageRequest,
    CreateLeadRequest,
)
from src.api.routes.product_suite import oisha_product_suite  # noqa: F401
from src.api.routes.sales_quality import (  # noqa: F401
    get_sales_quality_overview,
    _build_sales_quality_payload,
    _build_empty_sales_quality,
    _safe_json_list,
    _row_to_dict,
    _score_to_risk,
    _format_duration,
    _avatar,
)
from src.api.routes.system_dashboard import build_health_snapshot  # noqa: F401
from src.api.routes.health import (  # noqa: F401
    liveness_probe,
    production_readiness_probe,
)
from src.api.routes.telegram_routes import telegram_group_access  # noqa: F401
from src.api.routes.openclaw_gateway import (  # noqa: F401
    openclaw_webhook,
    openclaw_health,
    v1_models,
    v1_chat_completions,
)
from src.api.routes.amocrm_integration import (  # noqa: F401
    _process_amocrm_event as process_amocrm_event,
)
try:
    from src.agents.autonomous_sales_agent import AutonomousSalesAgent  # noqa: F401
except Exception:
    AutonomousSalesAgent = None  # type: ignore

# ---------------------------------------------------------------------------
# Entry Points
# ---------------------------------------------------------------------------

def run_api(host: str = "0.0.0.0", port: int = 8080):  # nosec
    from src.services.api_server.core import app
    uvicorn.run(app, host=host, port=port)

