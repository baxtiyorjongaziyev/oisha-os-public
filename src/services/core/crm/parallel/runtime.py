"""Runtime wiring, feature controls and seller scoping."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import HTTPException

from . import lead_identity
from .remote import AmoRemote
from .storage import SQLiteMirror, open_store
from .sync import TOMBSTONE_KINDS, Sync, retryable_pull

_delete_hints: set[str] = set()

logger = logging.getLogger(__name__)
_store = None
_initialized = False
_wake = asyncio.Event()
_disconnect_retry_at = 0.0
_lock = asyncio.Lock()


def enabled():
    return os.getenv("OISHA_CRM_PARALLEL_ENABLED", "0") == "1"


def writable():
    return enabled() and os.getenv("OISHA_CRM_PARALLEL_WRITEBACK", "0") == "1"


def worker_enabled():
    """Davriy nusxa ENABLED=1 boʻlsa ishlaydi; WORKER=0 uni alohida oʻchiradi."""
    return enabled() and os.getenv("OISHA_CRM_PARALLEL_WORKER", "1") != "0"


def interval_seconds():
    try:
        value = int(os.getenv("OISHA_CRM_PARALLEL_INTERVAL_SEC", "900"))
    except ValueError:
        value = 900
    return max(60, value)


def wake_delay_seconds():
    """Pause after a webhook so a burst of amoCRM events becomes one pull."""
    try:
        value = int(os.getenv("OISHA_CRM_PARALLEL_WAKE_DELAY_SEC", "10"))
    except ValueError:
        value = 10
    return min(max(1, value), 120)


def storage_status():
    """Describe only the instantiated CRM backend, without opening a database."""
    if not enabled():
        return "disabled"
    pool = getattr(_store, "pool", None)
    if pool is None:
        return "unknown"
    if isinstance(pool, SQLiteMirror):
        return "local_mirror"
    from src.database_pool import db_pool

    return "shared_pool" if pool is db_pool else "unknown"


def read_status():
    """Passive telemetry for this process, independent of general DB fallback."""
    if not enabled():
        return "disabled"
    return _store.reads.state if _store is not None else "unknown"


async def get_store(*, for_receipt=False):
    global _store, _initialized
    if _store is None:
        _store = open_store()
    # An inbound reservation is an atomic write. Never turn a read hold into
    # a bypass of that reservation or a blanket block of independent writes.
    if not for_receipt:
        await _store.reads.check(_store.sql)
    if not _initialized:
        async with _lock:
            if not _initialized:
                await _store.init()
                _initialized = True
    return _store


def get_remote():
    from src.api.routes.state import api_state
    client = api_state.amocrm_instance
    if client is None:
        from src.api.routes.amocrm_integration import _get_amocrm_instance
        client = _get_amocrm_instance()
    if client is None:
        raise HTTPException(503, "amoCRM ulanmagan")
    return AmoRemote(client)


def seller_scope(principal):
    """The seller's "Sotuvchi" enum ID, or None for staff who may see every lead.

    All sellers share one paid amoCRM user, so the responsible user cannot tell
    them apart. The "Sotuvchi" field can. The mapping is the same one the seller
    panel uses (``OISHA_CRM_SELLER_ENUM_MAP_JSON``) and fails closed.
    """
    from src.services.core.crm.seller_field import seller_enum
    return seller_enum(principal)


def visible_to(lead, enum):
    from src.services.core.crm.seller_field import lead_seller_enum
    return enum is None or lead_seller_enum(lead) == enum


async def owned_lead(store, lead_id, principal):
    enum = seller_scope(principal)
    lead = await store.get("leads", lead_id)
    if not lead_identity.current(lead, lead_id) or not visible_to(lead, enum):
        raise HTTPException(404, "Bitim topilmadi")
    return lead


async def _expire_seller_chats():
    """Old client text goes on schedule even when nobody writes or opens a card."""
    from ..seller_chats import data

    try:
        await data.expire(await data.store())
    except Exception as exc:
        logger.warning("Seller chat cleanup failed: %s", type(exc).__name__)


async def run_once(*, pull_only=False):
    if not enabled():
        return {"state": "disabled"}
    store = await get_store()
    await _expire_seller_chats()
    async with _lock:
        return await Sync(store, get_remote(), writeback=not pull_only and writable(),
                          delete_hints=_delete_hints).run()


def _resume_scan(result, was_paging):
    if not result or result.get("outbox_errors") or result.get("untrusted_scans"):
        return False
    # One incremental pass after the last page catches edits since the scan started.
    return bool((result.get("state") == "partial" and result.get("pending_scans"))
                or (was_paging and result.get("state") == "ready"))


async def worker(interval=None, delay=None):
    pull_only = was_paging = False
    deadline = 0.0
    while True:
        # Cleared before the run: an event that arrives during a pull still
        # triggers the next one instead of being lost.
        if _wake.is_set() or time.monotonic() >= deadline:
            pull_only = False
        _wake.clear()
        result = None
        try:
            if enabled():
                await get_store()
                result = await run_once(pull_only=True) if pull_only else await run_once()
        except Exception as exc:
            logger.warning("Parallel CRM sync unavailable: %s", type(exc).__name__)
        try:
            if enabled() and read_status() != "blocked":
                from .watch import check
                await check(await get_store())
        except Exception as exc:
            logger.warning("Parallel CRM watch failed: %s", type(exc).__name__)
        try:
            if enabled() and read_status() != "blocked":
                from .edit_watch import check as check_edits
                await check_edits(await get_store())
        except Exception as exc:
            logger.warning("Parallel CRM edit watch failed: %s", type(exc).__name__)
        if read_status() == "blocked":
            # Coalesce webhooks during the hold without losing deletion hints.
            await asyncio.sleep(_store.reads.remaining())
            continue
        # Extra pulls must neither dispatch writes nor postpone the normal tick.
        if not pull_only:
            deadline = time.monotonic() + (interval or interval_seconds())
        remaining = max(0, deadline - time.monotonic())
        # One inbound recovery after a regular attempt. Never repeat the outbox
        # or extend the original deadline when the extra attempt also fails.
        retry = not pull_only and retryable_pull(result)
        resume = remaining > 60 and (retry or _resume_scan(result, was_paging))
        was_paging = bool(result and result.get("pending_scans"))
        try:
            await asyncio.wait_for(_wake.wait(), timeout=60 if resume else remaining)
            pull_only = False
            await asyncio.sleep(wake_delay_seconds() if delay is None else delay)
        except TimeoutError:
            pull_only = resume


def wake():
    _wake.set()


NUDGE_KINDS = {"leads", "contacts", "companies", "customers", "notes", "task", "tasks", "talks",
               "unsorted"}


def wake_after_disconnect() -> bool:
    """Coalesce interrupted deliveries without inferring events or deletions."""
    global _disconnect_retry_at
    now = time.monotonic()
    if not worker_enabled() or now < _disconnect_retry_at or _wake.is_set():
        return False
    wake()
    _disconnect_retry_at = now + 60
    return True


def nudge(event) -> bool:
    """An amoCRM webhook arrived: pull changes now instead of at the next tick.

    The payload is never trusted or stored; it only says that something
    changed. The worker then reads amoCRM itself with the usual checkpoints.
    """
    if not worker_enabled() or not isinstance(event, dict):
        return False
    if not any(isinstance(key, str) and key.split("[", 1)[0] in NUDGE_KINDS for key in event):
        return False
    for key, payload in event.items():
        if not isinstance(key, str):
            continue
        kind, _, suffix = key.partition("[")
        if kind == "task":
            kind = "tasks"
        if kind in TOMBSTONE_KINDS and (
            suffix.startswith("delete]") or (not suffix and isinstance(payload, dict) and "delete" in payload)
        ):
            _delete_hints.add(kind)
    wake()
    return True


def start_worker():
    """Flag oʻchiq boʻlsa hech narsa ishga tushmaydi."""
    if not worker_enabled():
        return None
    logger.info("Parallel CRM worker started (every %ss)", interval_seconds())
    return asyncio.create_task(worker(), name="parallel-crm")


@asynccontextmanager
async def lifespan(app):
    """Yagona ishga tushirish joyi: `parallel_crm` routeri orqali app lifespanʼiga qoʻshiladi."""
    task = start_worker()
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
