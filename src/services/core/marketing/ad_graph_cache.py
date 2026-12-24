"""Resolve campaigns by exact ad ID and bound repeat requests for inaccessible ads."""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing

from src.services.core.marketing import attribution_store

logger = logging.getLogger(__name__)
_RETRY_AFTER = 24 * 60 * 60


def _open():
    # Do not initialize or migrate the attribution DB in the lead delivery path.
    path = attribution_store._DB_PATH.resolve()
    return sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.3)


def known_campaign(ad_id: str) -> tuple[str, str] | None:
    if not ad_id.isascii() or not ad_id.isdigit() or not ad_id.strip("0"):
        return None
    if not attribution_store._DB_PATH.is_file():
        return None
    try:
        with closing(_open()) as db:
            row = db.execute(
                """SELECT MIN(campaign_id), MIN(NULLIF(campaign_name, '')),
                          COUNT(DISTINCT NULLIF(campaign_name, ''))
                   FROM lead_attribution WHERE ad_id=? AND COALESCE(campaign_id, '') <> ''
                   HAVING COUNT(DISTINCT campaign_id)=1""", (ad_id,),
            ).fetchone()
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Campaign history unavailable (%s)", type(exc).__name__)
        return None
    if not row or not row[0].isascii() or not row[0].isdigit() or not row[0].strip("0"):
        return None
    return row[0], (row[1] if row[2] == 1 else "")


def deferred(ad_id: str, operation: str) -> bool:
    if not attribution_store._DB_PATH.is_file():
        return False
    try:
        with closing(_open()) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='meta_ad_retry'"
            ).fetchone():
                return False
            return bool(db.execute(
                "SELECT 1 FROM meta_ad_retry WHERE ad_id=? AND operation=? AND retry_at>?",
                (ad_id, operation, int(time.time())),
            ).fetchone())
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Ad retry state unavailable (%s)", type(exc).__name__)
        return False


def defer_object_error(ad_id: str, operation: str, status: int, error: dict) -> None:
    # Rate limits, temporary errors and auth errors keep their normal retry behavior.
    if status != 400 or error.get("code") != 100 or error.get("is_transient"):
        return
    if not attribution_store._DB_PATH.is_file():
        return
    now = int(time.time())
    try:
        with closing(_open()) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS meta_ad_retry (
                   ad_id TEXT, operation TEXT, retry_at INTEGER NOT NULL,
                   PRIMARY KEY (ad_id, operation))"""
            )
            db.execute("DELETE FROM meta_ad_retry WHERE retry_at<=?", (now,))
            db.execute(
                "INSERT OR REPLACE INTO meta_ad_retry VALUES (?, ?, ?)",
                (ad_id, operation, now + _RETRY_AFTER),
            )
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Ad retry state not saved (%s)", type(exc).__name__)
