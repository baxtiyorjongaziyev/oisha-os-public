"""Durable multi-channel delivery checkpoints for Meta Lead Ads."""
from __future__ import annotations

import asyncio
import datetime
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from .leadgen_history import open_ledger

_DB_PATH = Path(__file__).resolve().parents[4] / "data" / "leadgen_delivery.db"
_ROUTING_LOCK = asyncio.Lock()
RETRY_LIMIT = 10


@contextmanager
def _connection():
    with open_ledger(_DB_PATH) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS deliveries "
            "(leadgen_id TEXT PRIMARY KEY, lead_id INTEGER NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS leadgen_routing_state "
            "(key TEXT PRIMARY KEY, last_destination TEXT, count INTEGER DEFAULT 0, updated_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS leadgen_claims "
            "(leadgen_id TEXT PRIMARY KEY, claimed_at TEXT, pid INTEGER)"
        )
        # Safe schema migrations for multi-channel tracking
        for col, col_def in (
            ("amocrm_ok", "INTEGER DEFAULT 1"),
            ("sheets_ok", "INTEGER DEFAULT 0"),
            ("telegram_ok", "INTEGER DEFAULT 0"),
            ("destination", "TEXT DEFAULT ''"),
            ("retries", "INTEGER DEFAULT 0"),
            ("last_error", "TEXT DEFAULT ''"),
            ("updated_at", "TEXT DEFAULT ''"),
        ):
            try:
                conn.execute(f"ALTER TABLE deliveries ADD COLUMN {col} {col_def}")
            except sqlite3.OperationalError:
                pass
        yield conn


def record_lead_destination(destination: str) -> None:
    """Record last chosen destination in routing state table."""
    dest = (destination or "").strip().lower()
    if dest not in ("utc", "inhouse"):
        return
    now = datetime.datetime.now().isoformat()
    with _connection() as conn:
        conn.execute(
            "INSERT INTO leadgen_routing_state (key, last_destination, count, updated_at) "
            "VALUES ('split_destination', ?, 1, ?) "
            "ON CONFLICT(key) DO UPDATE SET "
            "last_destination = excluded.last_destination, "
            "count = leadgen_routing_state.count + 1, "
            "updated_at = excluded.updated_at",
            (dest, now),
        )


def get_lead_destination(leadgen_id: str) -> Optional[str]:
    """Return assigned destination ('utc' or 'inhouse') for a specific lead if already set."""
    with _connection() as conn:
        row = conn.execute(
            "SELECT destination FROM deliveries WHERE leadgen_id = ?", (str(leadgen_id),)
        ).fetchone()
    if row and row[0] in ("utc", "inhouse"):
        return str(row[0])
    return None


def get_lead_routing_mode() -> str:
    """Return active routing mode: 'split' (50/50), 'inhouse', or 'utc'.

    Priority:
    1. Environment variable: LEADGEN_ROUTING_MODE or LEADGEN_FORCE_DESTINATION
    2. Persistent database key: 'routing_mode' in leadgen_routing_state
    3. Default: 'inhouse' (UTC outsourcing stopped, owner-reported 2026-12-07)
    """
    env_mode = (
        os.getenv("LEADGEN_ROUTING_MODE") or os.getenv("LEADGEN_FORCE_DESTINATION") or ""
    ).strip().lower()
    if env_mode in ("inhouse", "utc", "split"):
        return env_mode

    try:
        with _connection() as conn:
            row = conn.execute(
                "SELECT last_destination FROM leadgen_routing_state WHERE key = 'routing_mode'"
            ).fetchone()
            if row and row[0]:
                db_mode = str(row[0]).strip().lower()
                if db_mode in ("inhouse", "utc", "split"):
                    return db_mode
    except Exception:
        pass

    return "inhouse"


def set_lead_routing_mode(mode: str) -> str:
    """Set persistent routing mode: 'split', 'inhouse', or 'utc'."""
    clean_mode = (mode or "").strip().lower()
    if clean_mode not in ("inhouse", "utc", "split"):
        raise ValueError(f"Invalid routing mode: {mode}. Must be 'inhouse', 'utc', or 'split'")
    now = datetime.datetime.now().isoformat()
    with _connection() as conn:
        conn.execute(
            "INSERT INTO leadgen_routing_state (key, last_destination, count, updated_at) "
            "VALUES ('routing_mode', ?, 1, ?) "
            "ON CONFLICT(key) DO UPDATE SET "
            "last_destination = excluded.last_destination, "
            "count = leadgen_routing_state.count + 1, "
            "updated_at = excluded.updated_at",
            (clean_mode, now),
        )
    return clean_mode


def get_next_lead_destination() -> str:
    """Return 'utc' or 'inhouse' based on active routing mode or 50/50 alternation."""
    mode = get_lead_routing_mode()
    if mode in ("inhouse", "utc"):
        return mode

    with _connection() as conn:
        row = conn.execute(
            "SELECT last_destination FROM leadgen_routing_state WHERE key = 'split_destination'"
        ).fetchone()
        if not row or not row[0]:
            d_row = conn.execute(
                "SELECT destination FROM deliveries "
                "WHERE destination IN ('utc', 'inhouse') "
                "ORDER BY updated_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
            if not d_row or not d_row[0]:
                return "utc"
            row = d_row
    last_dest = str(row[0]).strip().lower()
    return "inhouse" if last_dest == "utc" else "utc"


def resolve_lead_destination(
    leadgen_id: str, existing_pipeline_id: Any = None
) -> tuple[str, bool]:
    """Resolve destination and whether to advance rotation for a leadgen event."""
    saved = get_lead_destination(leadgen_id)
    if saved:
        return saved, False

    mode = get_lead_routing_mode()
    if mode in ("inhouse", "utc"):
        return mode, True

    if existing_pipeline_id is not None:
        from src.services.core.crm.amocrm_pipeline_config import (
            TARGET_LEADS_INHOUSE_PIPELINE_ID,
            UTC_PIPELINE_ID,
        )
        try:
            pid = int(existing_pipeline_id)
            if pid == int(TARGET_LEADS_INHOUSE_PIPELINE_ID):
                return "inhouse", False
            if pid == int(UTC_PIPELINE_ID):
                return "utc", False
        except (TypeError, ValueError):
            pass

    return get_next_lead_destination(), (existing_pipeline_id is None)



def get_crm_checkpoint(leadgen_id: str) -> int | None:
    """Return AmoCRM lead ID if already checkpointed."""
    with _connection() as conn:
        row = conn.execute(
            "SELECT lead_id FROM deliveries WHERE leadgen_id = ?", (leadgen_id,)
        ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def get_leadgen_id_by_lead_id(lead_id: int) -> str | None:
    """Reverse lookup: AmoCRM lead ID -> Meta leadgen_id (Lead Ads lidi bo'lsa)."""
    with _connection() as conn:
        row = conn.execute(
            "SELECT leadgen_id FROM deliveries WHERE lead_id = ? ORDER BY rowid DESC LIMIT 1",
            (int(lead_id),),
        ).fetchone()
    return str(row[0]) if row and row[0] else None


def save_crm_checkpoint(
    leadgen_id: str, lead_id: int, destination: str = "", advance_rotation: bool = True,
    queue_capi: bool = False, event_time: int | None = None,
) -> None:
    """Save AmoCRM lead checkpoint and destination.

    advance_rotation=False: lead joined an existing deal, so the 50/50 split must not move.
    """
    if destination and advance_rotation:
        record_lead_destination(destination)
    now = datetime.datetime.now().isoformat()
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fresh = queue_capi and not conn.execute(
            "SELECT 1 FROM deliveries WHERE leadgen_id=?", (str(leadgen_id),)
        ).fetchone()
        conn.execute(
            "INSERT INTO deliveries (leadgen_id, lead_id, amocrm_ok, sheets_ok, telegram_ok, destination, updated_at) "
            "VALUES (?, ?, 1, 0, 0, ?, ?) "
            "ON CONFLICT(leadgen_id) DO UPDATE SET "
            "lead_id = excluded.lead_id, amocrm_ok = 1, "
            "destination = CASE WHEN excluded.destination != '' THEN excluded.destination ELSE deliveries.destination END, "
            "updated_at = excluded.updated_at",
            (str(leadgen_id), int(lead_id), destination, now),
        )
        if queue_capi:
            from src.services.core.instagram.leadgen_capi_outbox import enqueue_in_checkpoint
            if enqueue_in_checkpoint(conn, leadgen_id, lead_id) and fresh:
                from .leadgen_capi_receipts import register
                if not register(conn, str(leadgen_id), int(lead_id), event_time):
                    from ..marketing.meta_capi_store import queue_lead
                    queue_lead(conn, leadgen_id, lead_id, event_time)


def record_delivery_status(
    leadgen_id: str,
    lead_id: Optional[int],
    amocrm_ok: bool,
    sheets_ok: bool,
    telegram_ok: bool,
    error: str = "",
    destination: str = "",
) -> None:
    """Record delivery outcome for all 3 channels: AmoCRM, Sheets, and Telegram."""
    if destination:
        record_lead_destination(destination)
    now = datetime.datetime.now().isoformat()
    lid = int(lead_id) if lead_id is not None else None
    with _connection() as conn:
        conn.execute(
            "INSERT INTO deliveries (leadgen_id, lead_id, amocrm_ok, sheets_ok, telegram_ok, destination, last_error, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(leadgen_id) DO UPDATE SET "
            "lead_id = COALESCE(excluded.lead_id, deliveries.lead_id), "
            "amocrm_ok = excluded.amocrm_ok, "
            "sheets_ok = excluded.sheets_ok, "
            "telegram_ok = excluded.telegram_ok, "
            "destination = CASE WHEN excluded.destination != '' THEN excluded.destination ELSE deliveries.destination END, "
            "last_error = excluded.last_error, "
            "updated_at = excluded.updated_at",
            (str(leadgen_id), lid, int(amocrm_ok), int(sheets_ok), int(telegram_ok), destination, error, now),
        )


def mark_channel_delivered(leadgen_id: str, channel: str) -> None:
    """Mark a specific channel as successfully delivered."""
    now = datetime.datetime.now().isoformat()
    clean_id = str(leadgen_id)
    with _connection() as conn:
        if channel == "amocrm":
            conn.execute("UPDATE deliveries SET amocrm_ok = 1, updated_at = ? WHERE leadgen_id = ?", (now, clean_id))
        elif channel == "sheets":
            conn.execute("UPDATE deliveries SET sheets_ok = 1, updated_at = ? WHERE leadgen_id = ?", (now, clean_id))
        elif channel == "telegram":
            conn.execute("UPDATE deliveries SET telegram_ok = 1, updated_at = ? WHERE leadgen_id = ?", (now, clean_id))


def get_pending_deliveries(limit: int = 50, min_age_seconds: int = 0, *, after_rowid: int = 0) -> List[Dict[str, Any]]:
    """Return deliveries where any of AmoCRM, Sheets, or Telegram has not succeeded.

    min_age_seconds: skip rows touched more recently than this — the router writes
    the checkpoint (telegram_ok=0) before it sends, so a fresh row is usually in flight.
    """
    cutoff = (datetime.datetime.now() - datetime.timedelta(seconds=min_age_seconds)).isoformat()
    with _connection() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        exclude = ""
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='deliveries_archive'").fetchone():
            exclude = "AND NOT EXISTS(SELECT 1 FROM deliveries_archive a WHERE a.leadgen_id=deliveries.leadgen_id) "
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_crm_receipts'").fetchone():
            exclude += ("AND NOT EXISTS(SELECT 1 FROM meta_crm_receipts r WHERE r.leadgen_id=deliveries.leadgen_id "
                        "AND r.lead_id IS NOT NULL AND r.lead_id IS NOT deliveries.lead_id) ")
        rows = conn.execute(
            "SELECT rowid AS queue_order, leadgen_id, lead_id, amocrm_ok, sheets_ok, telegram_ok, "  # nosec B608
            "destination, retries, last_error, updated_at "
            "FROM deliveries "
            "WHERE (amocrm_ok = 0 OR sheets_ok = 0 OR telegram_ok = 0) "
            "AND retries < ? "
            "AND updated_at <= ? "
            + exclude + "ORDER BY (rowid>?) DESC, rowid ASC LIMIT ?",
            (RETRY_LIMIT, cutoff, after_rowid, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def increment_delivery_retry(leadgen_id: str, error: str = "") -> None:
    """Increment retry counter for a pending lead."""
    now = datetime.datetime.now().isoformat()
    with _connection() as conn:
        conn.execute(
            "UPDATE deliveries SET retries = retries + 1, last_error = ?, updated_at = ? "
            "WHERE leadgen_id = ?",
            (error, now, str(leadgen_id)),
        )


def get_delivery_summary(hours: int = 24) -> Dict[str, Any]:
    """Return delivery statistics for the given time window."""
    since = (datetime.datetime.now() - datetime.timedelta(hours=hours)).isoformat()
    with _connection() as conn:
        row = conn.execute(
            "SELECT "
            "count(1) as total, "
            "sum(CASE WHEN amocrm_ok = 1 THEN 1 ELSE 0 END) as amo_count, "
            "sum(CASE WHEN sheets_ok = 1 THEN 1 ELSE 0 END) as sheets_count, "
            "sum(CASE WHEN telegram_ok = 1 THEN 1 ELSE 0 END) as tg_count, "
            "sum(CASE WHEN (amocrm_ok = 0 OR sheets_ok = 0 OR telegram_ok = 0) THEN 1 ELSE 0 END) as pending "
            "FROM deliveries WHERE updated_at >= ?",
            (since,),
        ).fetchone()

    total = row[0] or 0
    return {
        "total": total,
        "amocrm_ok": row[1] or 0,
        "sheets_ok": row[2] or 0,
        "telegram_ok": row[3] or 0,
        "pending": row[4] or 0,
        "hours": hours,
    }


def is_delivery_complete(leadgen_id: str) -> bool:
    """Match all three confirmations on the same exact event and CRM target."""
    from .leadgen_checkpoints import DeliveryReview, intake_status

    try:
        prior = intake_status(leadgen_id)
    except DeliveryReview:
        return False
    return prior is not None and prior.complete


def get_delivery_channel_status(leadgen_id: str) -> Dict[str, bool]:
    """Return status of individual channels for a lead (AmoCRM, Sheets, Telegram)."""
    with _connection() as conn:
        row = conn.execute(
            "SELECT amocrm_ok, sheets_ok, telegram_ok FROM deliveries WHERE leadgen_id = ?",
            (str(leadgen_id),)
        ).fetchone()
    if not row:
        return {"amocrm": False, "sheets": False, "telegram": False}
    return {
        "amocrm": bool(row[0]),
        "sheets": bool(row[1]),
        "telegram": bool(row[2]),
    }


_CLAIM_TTL_SEC = int(os.getenv("LEADGEN_CLAIM_TTL_SEC", "900"))


def try_claim_leadgen(leadgen_id: str, pid: int = 0) -> bool:
    """Atomic cross-process claim for a leadgen ID. Returns True if claimed, False if already claimed."""
    clean_id = str(leadgen_id or "").strip()
    if not clean_id:
        return False
    now_dt = datetime.datetime.now()
    now = now_dt.isoformat()
    # Claim hech qachon bo'shatilmaydi: jarayon claim'dan keyin o'lsa yoki
    # yetkazish yiqilsa (OOM, restart, AmoCRM xatosi), lead abadiy "already
    # claimed" bo'lib qolardi (2026-09-30..10-02 da 67 ta lead shunday tiqildi).
    # Eskirgan claim'ni atomik shartli UPDATE bilan qayta olamiz.
    stale_before = (now_dt - datetime.timedelta(seconds=_CLAIM_TTL_SEC)).isoformat()
    with _connection() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO leadgen_claims (leadgen_id, claimed_at, pid) VALUES (?, ?, ?)",
            (clean_id, now, pid),
        )
        if cursor.rowcount > 0:
            return True
        cursor = conn.execute(
            "UPDATE leadgen_claims SET claimed_at = ?, pid = ? WHERE leadgen_id = ? AND claimed_at < ?",
            (now, pid, clean_id, stale_before),
        )
        return cursor.rowcount > 0



