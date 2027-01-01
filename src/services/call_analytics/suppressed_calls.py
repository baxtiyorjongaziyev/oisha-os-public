"""Ataylab yozilmagan qoʻngʻiroqlar roʻyxati: faqat ID, mazmunsiz.

``call_analyses`` ga boʻsh qator qoʻshilmaydi: u yerdan oʻqiydigan hisobotlar uni 0 ball deb sanardi.
"""
from __future__ import annotations

import logging
from typing import Any

from src.services.core.call_events import CallEventLog
from src.services.utils.db_rows import execute_write, fetch_rows

logger = logging.getLogger(__name__)

_CREATE = "CREATE TABLE IF NOT EXISTS suppressed_calls (call_id TEXT PRIMARY KEY)"


async def mark_suppressed(db: Any, call_id: str) -> None:
    """Keyingi skan shu qoʻngʻiroqni qayta tahlil qilmasin."""
    if not db or not call_id:
        return
    try:
        await execute_write(db, _CREATE)
        await execute_write(db, "INSERT OR IGNORE INTO suppressed_calls (call_id) VALUES (?)", [call_id])
        await CallEventLog(db).mark_analyzed(call_id)
    except Exception as exc:
        logger.warning("[CALL-PRIVATE] Belgi saqlanmadi: %s", type(exc).__name__)


async def is_suppressed(db: Any, call_id: str) -> bool:
    if not db or not call_id:
        return False
    try:
        return bool(await fetch_rows(db, "SELECT call_id FROM suppressed_calls WHERE call_id = ?", [call_id]))
    except Exception:  # jadval hali yoʻq
        return False
