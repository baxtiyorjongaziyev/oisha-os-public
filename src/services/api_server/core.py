"""
Core FastAPI application creation, middleware, router inclusions, and lifespan.
"""
import asyncio
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

import src.services.api_server.dashboard as dashboard_module
import src.services.api_server.oauth as oauth_module
import src.services.api_server.webhooks as webhooks_module
from src.api.routes.state import api_state
from src.services.api_server.helpers import (
    add_activity,
    mark_heartbeat,
)
from src.settings import settings

logger = logging.getLogger(__name__)

limiter = Limiter(key_func=get_remote_address)


async def _prepare_attendance() -> None:
    """Warm up the attendance schema; on failure the next request retries it."""
    from src.api.routes.attendance_routes import _ready_db

    started = time.perf_counter()
    try:
        await _ready_db()
    except Exception:
        logger.exception("[ATTENDANCE] startup initialization failed; next request will retry")
        return
    logger.info("[ATTENDANCE] startup initialization finished in %.3fs", time.perf_counter() - started)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from src.services.core.instagram.config_guard import check_meta_config

    check_meta_config()
    # In the background: uvicorn opens the port only after startup, and this takes
    # ~25s on prod (nginx 502). Attendance routes await _ready_db() themselves.
    attendance_task = asyncio.create_task(_prepare_attendance(), name="attendance_startup_init")
    mark_heartbeat("api")
    add_activity("api_started", "ok", {"event": "lifespan_start"})
    yield
    attendance_task.cancel()
    await asyncio.gather(attendance_task, return_exceptions=True)
    add_activity("api_stopped", "ok", {"event": "lifespan_shutdown"})


app = FastAPI(title="Oisha-OS Enterprise API", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.middleware("http")
async def hold_webhooks_during_boot(request: Request, call_next):
    """503 makes senders retry; a 200 before services are wired would lose the event."""
    path = request.url.path
    if api_state.booting and request.method == "POST" and ("webhook" in path or path.endswith("/payme")):
        return JSONResponse({"detail": "starting"}, status_code=503, headers={"Retry-After": "30"})
    return await call_next(request)


# OAuth2 Middleware for MCP Endpoints
@app.middleware("http")
async def verify_oauth_for_mcp(request: Request, call_next):
    if request.url.path.startswith("/telegram-mcp"):
        if request.method == "OPTIONS":
            return await call_next(request)

        auth_header = request.headers.get("Authorization")
        expected_token = getattr(settings, "OISHA_API_SECRET", "")

        is_authorized = False
        if expected_token and auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ")[1]
            if token and expected_token and hmac.compare_digest(token.encode("utf-8"), expected_token.encode("utf-8")):
                is_authorized = True

        if not is_authorized:
            return JSONResponse(
                {"detail": "Unauthorized. Bearer token missing or invalid."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

    return await call_next(request)


# Include internal subpackage routers
app.include_router(webhooks_module.router)
app.include_router(oauth_module.router)
app.include_router(dashboard_module.router)

# Include existing routers
from src.api import admin, dashboard
from src.api.live_monitor import router as live_monitor_router

app.include_router(dashboard.router)
app.include_router(admin.router)
app.include_router(live_monitor_router)

# Hisobchi MCP router
try:
    from src.services.core.hisobchi_mcp import mcp_router
    if mcp_router is not None:
        app.include_router(mcp_router)
        logger.info("[MCP] Hisobchi MCP router mounted at /mcp")
except Exception as exc:
    logger.warning("[MCP] Hisobchi MCP router not mounted: %s", exc)

# NOTE: the old "/telegram-mcp" SSE mount (scripts/oisha_mcp_server.py) was
# removed from here. It called Telegram/AmoCRM mutation tools directly
# (bearer-secret authenticated) without going through the owner-approval
# gateway (services/core/telegram_mcp/, ports 8765/8766) that CLAUDE.md and
# docs/telegram-mcp-chatgpt.md document as the only sanctioned integration
# path — the docs themselves warn against using "/telegram-mcp/sse" directly.
# scripts/oisha_mcp_server.py itself is unchanged and still usable in its
# original stdio mode (e.g. for a local Claude Desktop MCP config).


# Include route modules
from src.api.routes.ai_analytics import router as ai_router
from src.api.routes.amocrm_chats import router as amocrm_chats_router
from src.api.routes.tg_media import router as tg_media_router
from src.api.routes.amocrm_integration import router as amocrm_router
from src.api.routes.attendance_routes import pages_router as attendance_pages_router
from src.api.routes.tg_connect_routes import pages_router as tg_connect_pages_router
from src.api.routes.tg_connect_routes import router as tg_connect_router
from src.api.routes.tg_connect_mcp import router as tg_connect_mcp_router
from src.api.routes.attendance_routes import router as attendance_router
from src.api.routes.attendance_setup_routes import router as attendance_setup_router
from src.api.routes.business_commands import router as business_commands_router
from src.api.routes.callback_widget import router as callback_widget_router
from src.api.routes.callmaster_routes import router as callmaster_router
from src.api.routes.capi_platform import router as capi_platform_router
from src.api.routes.chat_manager import router as chat_manager_router
from src.api.routes.instagram_flows import router as instagram_flows_router
from src.api.routes.instagram_rules import router as instagram_rules_router
from src.api.routes.chat_widget import router as chat_router
from src.api.routes.website_storage import router as website_storage_router
from src.api.routes.client_qa import router as client_qa_router
from src.api.routes.crm_auth_routes import router as crm_auth_router
from src.api.routes.drive_oauth_routes import router as drive_oauth_router
from src.api.routes.crm_call_routes import router as crm_call_router
from src.api.routes.crm_dashboard import router as crm_dashboard_router
from src.api.routes.crm_dialer import router as crm_dialer_router
from src.api.routes.crm_enterprise_routes import router as crm_enterprise_router
from src.api.routes.crm_reports import router as crm_reports_router
from src.api.routes.dashboard_overview import router as dashboard_overview_router
from src.api.routes.erp_routes import router as erp_router
from src.api.routes.finance_ai import router as finance_ai_router
from src.api.routes.finance_dashboard import router as finance_dashboard_router
from src.api.routes.health import liveness_probe
from src.api.routes.health import router as health_router
from src.api.routes.instagram_routes import router as instagram_router
from src.api.routes.whatsapp_routes import router as whatsapp_router
from src.api.routes.marketing_dashboard import router as marketing_router
from src.api.routes.agency_mcp import router as agency_mcp_router
from src.api.routes.metasell_dashboard import router as metasell_dashboard_router
from src.api.routes.openclaw_gateway import router as openclaw_router
from src.api.routes.parallel_crm import router as parallel_crm_router
from src.api.routes.payme import router as payme_router
from src.api.routes.product_suite import router as product_router
from src.api.routes.sales_quality import router as sales_quality_router
from src.api.routes.seller_panel import router as seller_panel_router
from src.services.sales_quality.console_routes import router as sales_quality_console_router
from src.api.routes.simple_crm import router as simple_crm_router
from src.api.routes.system_dashboard import router as system_router
from src.api.routes.telegram_mcp import router as telegram_mcp_router
from src.api.routes.telegram_routes import router as telegram_router
from src.api.routes.telephony import router as telephony_router
from src.api.routes.twenty_calls import router as twenty_calls_router
from src.api.routes.twenty_moizvonki import router as twenty_moizvonki_router
from src.api.routes.oisha_crm_routes import router as oisha_crm_router
from src.api.routes.task_registry_routes import router as task_registry_router
from src.api.routes.observation_routes import router as observation_router
from src.api.routes.lessons_routes import router as lessons_router

app.include_router(health_router)
app.include_router(telegram_router)
app.include_router(telegram_mcp_router)
app.include_router(system_router)
app.include_router(sales_quality_router)
app.include_router(sales_quality_console_router)
app.include_router(chat_router)
app.include_router(website_storage_router)
app.include_router(amocrm_router)
app.include_router(amocrm_chats_router)
app.include_router(tg_media_router)
app.include_router(openclaw_router)
app.include_router(ai_router)
app.include_router(erp_router)
app.include_router(instagram_router)
app.include_router(whatsapp_router)
app.include_router(product_router)
app.include_router(business_commands_router)
app.include_router(crm_dashboard_router)
app.include_router(parallel_crm_router)
app.include_router(twenty_calls_router)
app.include_router(simple_crm_router)
app.include_router(seller_panel_router)
app.include_router(chat_manager_router)
app.include_router(instagram_flows_router)
app.include_router(instagram_rules_router)
app.include_router(crm_reports_router)
app.include_router(finance_dashboard_router)
app.include_router(finance_ai_router)
app.include_router(marketing_router)
app.include_router(agency_mcp_router)
app.include_router(capi_platform_router)
app.include_router(callmaster_router)
app.include_router(dashboard_overview_router)
app.include_router(client_qa_router)
app.include_router(payme_router)
app.include_router(callback_widget_router)
app.include_router(telephony_router)
app.include_router(attendance_router)
app.include_router(attendance_pages_router)
app.include_router(attendance_setup_router)
app.include_router(tg_connect_mcp_router)
app.include_router(tg_connect_router)
app.include_router(tg_connect_pages_router)
app.include_router(crm_dialer_router)
app.include_router(crm_auth_router)
app.include_router(drive_oauth_router)
app.include_router(crm_call_router)
app.include_router(crm_enterprise_router)
app.include_router(twenty_moizvonki_router)
app.include_router(oisha_crm_router)
app.include_router(task_registry_router)
app.include_router(observation_router)
app.include_router(lessons_router)
app.include_router(metasell_dashboard_router)
app.include_router(metasell_dashboard_router, prefix="/api/dashboard")
app.include_router(metasell_dashboard_router, prefix="/api/cockpit")

# Seller list and monthly sales plan: read by the daily report, owner panel and callbacks.
from src.services.core.crm import sales_seed

sales_seed.prepare()

app.add_api_route("/health", liveness_probe, methods=["GET"], include_in_schema=False)
app.add_api_route("/healthz", liveness_probe, methods=["GET"], include_in_schema=False)
app.add_api_route("/healthz/", liveness_probe, methods=["GET"], include_in_schema=False)

# Mount Static Files
static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

# CORS Middleware
_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
    "*",
]

# allow_credentials=False: "*" bilan credentials=True boʻlsa Starlette soʻrov
# Originʼini qaytaradi — istalgan sayt admin cookie bilan API javobini oʻqiy
# oladi. Vidjetlar cookie ishlatmaydi, dashboard esa Nginx orqali same-origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
