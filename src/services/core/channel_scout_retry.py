"""Suspend only confirmed invalid configured usernames until the next day."""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)
_PATH = Path(__file__).resolve().parents[3] / "data" / "channel_scout_retry.sqlite"
_RECHECK_SECONDS = 24 * 60 * 60


def deferred() -> set[str]:
    """Only known targets are consulted by the caller. A cache failure cannot stop a scan."""
    try:
        if not _PATH.is_file():
            return set()
        with closing(sqlite3.connect(_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
            now = int(time.time())
            return {r[0] for r in db.execute(
                "SELECT handle FROM retries WHERE ? < retry_at AND retry_at <= ?",
                (now, now + _RECHECK_SECONDS),
            )}
    except (OSError, sqlite3.Error) as exc:
        logger.warning("[SCOUT] Retry status unavailable: %s", type(exc).__name__)
        return set()


def defer(handles: set[str]) -> None:
    """Store only configured handles. Never persist Telegram IDs, titles or messages."""
    now = int(time.time())
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(_PATH, timeout=0.3)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS retries (handle TEXT PRIMARY KEY, retry_at INTEGER NOT NULL)")
            db.execute("DELETE FROM retries WHERE retry_at <= ?", (now,))
            db.executemany(
                "INSERT OR REPLACE INTO retries (handle, retry_at) VALUES (?, ?)",
                [(handle, now + _RECHECK_SECONDS) for handle in handles],
            )
    except (OSError, sqlite3.Error) as exc:
        logger.warning("[SCOUT] Retry status not saved: %s", type(exc).__name__)
