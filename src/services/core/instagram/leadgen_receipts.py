"""Local reservations for Meta submissions when the cloud database refuses reads."""
from __future__ import annotations

import time

from .leadgen_delivery import _connection

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta_crm_receipts (
    leadgen_id TEXT PRIMARY KEY,
    phase TEXT NOT NULL,
    contact_id INTEGER,
    lead_id INTEGER,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


class ReceiptConflict(RuntimeError):
    """Another worker advanced the reservation. Never repeat its POST."""


def receipt(mid):
    with _connection() as conn:
        conn.execute(_SCHEMA)
        return conn.execute(
            "SELECT phase,contact_id,lead_id FROM meta_crm_receipts WHERE leadgen_id=?", (mid,)
        ).fetchone()


def advance(mid, expected, phase, contact=None, lead=None):
    """Compare and swap before each remote write. Never store the customer payload."""
    with _connection() as conn:
        conn.execute(_SCHEMA)
        if expected is None:
            changed = conn.execute(
                "INSERT OR IGNORE INTO meta_crm_receipts(leadgen_id,phase,contact_id,lead_id) VALUES(?,?,?,?)",
                (mid, phase, contact, lead),
            )
        else:
            changed = conn.execute(
                """UPDATE meta_crm_receipts SET phase=?,contact_id=COALESCE(?,contact_id),
                   lead_id=COALESCE(?,lead_id),updated_at=CURRENT_TIMESTAMP
                   WHERE leadgen_id=? AND phase=?""", (phase, contact, lead, mid, expected),
            )
        if changed.rowcount != 1:
            raise ReceiptConflict


def record_missing_phone(mid):
    """Keep a diagnostic only. Never reserve a write or choose its recovery path."""
    now = int(time.time())
    with _connection() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS meta_phone_gaps (
                leadgen_id TEXT PRIMARY KEY, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO meta_phone_gaps(leadgen_id,first_seen,last_seen) VALUES(?,?,?)
               ON CONFLICT(leadgen_id) DO UPDATE SET last_seen=MAX(last_seen,excluded.last_seen)""",
            (mid, now, now),
        )


def record_phone_hold(mid, reason):
    """Store only a diagnostic and its exact event key. Never modify a delivery or reservation."""
    if reason not in ("invalid_phone", "phone_conflict"):
        raise ValueError("Unknown phone diagnosis")
    now = int(time.time())
    with _connection() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS meta_phone_holds (
                leadgen_id TEXT PRIMARY KEY, reason TEXT NOT NULL,
                first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO meta_phone_holds(leadgen_id,reason,first_seen,last_seen) VALUES(?,?,?,?)
               ON CONFLICT(leadgen_id) DO UPDATE SET reason=excluded.reason,last_seen=excluded.last_seen
               WHERE last_seen<=excluded.last_seen""",
            (mid, reason, now, now),
        )


async def hold_phone(mid, reason):
    import asyncio
    import logging
    import sqlite3

    try:
        await asyncio.to_thread(record_phone_hold, mid, reason)
    except (OSError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning("Meta form hold unavailable: %s", type(exc).__name__)


def held_before_retry(mid, changed_at):
    """An old normalized Hunter row cannot resolve a newer conflicting form."""
    with _connection() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_phone_holds'").fetchone():
            return False
        row = conn.execute("SELECT last_seen FROM meta_phone_holds WHERE leadgen_id=?", (mid,)).fetchone()
        return bool(row and (type(changed_at) is not int or type(row[0]) is not int or changed_at <= row[0]))
