"""Shared state for api_server route modules.

Usage:
    from src.api.routes.state import api_state
    api_state.db_instance  # access the database

This module is imported immediately before the main FastAPI application is
constructed. It installs the central access middleware on that named app so
private routers cannot accidentally be mounted without authorization.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Dict

from fastapi import FastAPI

from src.api.security import ApiAccessMiddleware


def _install_oisha_security_boundary() -> None:
    if getattr(FastAPI, "_oisha_security_boundary_installed", False):
        return

    original_init = FastAPI.__init__

    def secured_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        if kwargs.get("title") == "Oisha-OS Enterprise API":
            self.add_middleware(ApiAccessMiddleware)

    FastAPI.__init__ = secured_init
    FastAPI._oisha_security_boundary_installed = True


_install_oisha_security_boundary()


@dataclass
class APIState:
    """Mutable shared state accessed by all route modules."""

    # True while boot is still wiring the fields below; webhooks get 503 meanwhile.
    booting: bool = False
    user_client: Any = None
    db_instance: Any = None
    msg_controller: Any = None
    action_parser: Any = None
    audit_agent: Any = None
    amocrm_instance: Any = None
    finance_source: Any = None

    # Queues
    command_queue: Any = field(default_factory=asyncio.Queue)
    outgoing_messages: Any = field(default_factory=asyncio.Queue)

    # Telegram Business connections
    business_connections: Dict[str, Any] = field(default_factory=dict)
    _userbot_group_access_snapshot: Dict[str, Any] = field(default_factory=dict)
    _telegram_ai_ingress_status: Dict[str, Any] = field(default_factory=dict)
    telegram_ai_ingress_enabled: bool = True
    telegram_ai_ingress_reason: str = "enabled"

    # Health / caching
    cached_status: Dict[str, Any] = field(default_factory=dict)
    _health_db_snapshot_cache: Dict[str, Any] = field(default_factory=dict)
    _HEALTH_DB_TIMEOUT_SECONDS: float = 5.0
    last_heartbeat: Dict[str, Any] = field(default_factory=dict)
    recent_activity: Any = field(default_factory=list)

    # Heartbeat
    _last_heartbeat_at: Any = None
    _boot_at: Any = field(
        default_factory=lambda: __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        )
    )
    _heartbeat_stale_seconds: int = 120

    # CRM audit
    cached_crm_audit: Dict[str, Any] = field(default_factory=dict)
    system_activities: Any = field(default_factory=list)
    legacy_runtime_inventory_cache: Any = None

    # AmoCRM backfill
    _call_backfill_task: Any = None
    _call_backfill_last_status: Dict[str, Any] = field(default_factory=dict)

    # Bot-to-bot
    _bot2bot_tracker: Dict[str, list] = field(default_factory=dict)
    BOT2BOT_MAX_ROUNDS: int = 3
    BOT2BOT_COOLDOWN_SEC: int = 300

    # AI analytics
    _quality_analyzer: Any = None
    _call_analytics: Any = None
    _ai_task_manager: Any = None
    _conversation_engine: Any = None


# Singleton — imported by all route modules
api_state = APIState()
