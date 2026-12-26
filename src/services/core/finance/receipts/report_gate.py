"""Wait for the finance group's receipt cards before taking a daily snapshot."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)
_pause = asyncio.sleep
START_DELAY = 2
WAIT_SECONDS = 300
POLL_SECONDS = 2
RECENT_ACTIVITY = timedelta(minutes=10)


async def _recent(db: Any, chat_id: int, since: datetime) -> dict[str, dict]:
    # Only receipt:<chat>:<numeric source> keys, never receipt_file or receipt_reply.
    prefix = f"receipt:{int(chat_id)}:"
    conn = await db.get_connection()
    async with conn.execute(
        "SELECT key, value FROM kv_settings WHERE key GLOB ? AND updated_at >= ?",
        (prefix + "[0-9]*", since.isoformat()),
    ) as cursor:
        rows = await cursor.fetchall()
    result = {}
    for row in rows:
        key, raw = (row["key"], row["value"]) if isinstance(row, dict) else row
        value = json.loads(raw) if raw else None
        if isinstance(value, dict):
            result[key] = value
    return result


async def wait_for_receipts(db: Any, chat_id: int, day: date) -> set[str] | None:
    """Return IDs that must be visible, or None if reconciliation is still unsafe."""
    # A photo in an album may wait for its caption before the reading state exists.
    await asyncio.sleep(START_DELAY)
    try:
        return await asyncio.wait_for(_settled(db, chat_id, day), WAIT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning("[DAILY-REPORT] date=%s receipt wait expired", day)
        return None


async def _settled(db: Any, chat_id: int, day: date) -> set[str] | None:
    # KVRepository uses host-local timestamps. Keep this cutoff fixed throughout
    # the wait so a pending draft cannot age out while it is being processed.
    since = datetime.now() - RECENT_ACTIVITY
    waiting: set[str] = set()
    expected: set[str] = set()
    while True:
        states = await _recent(db, chat_id, since)
        if waiting - states.keys():
            return None  # A failed ingest may have cleared its state.
        for key, state in states.items():
            status = state.get("status")
            receipt_day = (state.get("draft") or {}).get("date")
            if status in ("rejected", "ignored") or (receipt_day and receipt_day != day.isoformat()):
                waiting.discard(key)
            elif status == "done" and state.get("record_id"):
                expected.add(state["record_id"])
                waiting.discard(key)
            elif status in ("pending", "reading"):
                waiting.add(key)
            else:
                return None
        if not waiting:
            return expected
        await _pause(POLL_SECONDS)
