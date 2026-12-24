"""Persistent cache and daily quota for seller phone -> Telegram lookups.

Every Telegram lookup costs the account a slice of its hidden contact-import
limit, so a number found in the last ``CACHE_TTL_SEC`` is served from here and
the total lookups per Tashkent day are capped.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

CACHE_TTL_SEC = 30 * 86400
NOT_FOUND_TTL_SEC = 3 * 86400
_TASHKENT = timezone(timedelta(hours=5))

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tg_phone_lookup_cache (
        phone TEXT PRIMARY KEY,
        found INTEGER NOT NULL,
        payload TEXT,
        looked_up_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS tg_phone_lookup_quota (
        day TEXT PRIMARY KEY,
        used INTEGER NOT NULL DEFAULT 0
    )""",
)
_LOCK = asyncio.Lock()


def tashkent_day(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    return datetime.fromtimestamp(ts, _TASHKENT).strftime("%Y-%m-%d")


async def ensure_schema(db_pool: Any) -> None:
    if getattr(db_pool, "_tg_phone_lookup_schema", False):
        return
    async with _LOCK:
        if getattr(db_pool, "_tg_phone_lookup_schema", False):
            return
        for ddl in _SCHEMA:
            await db_pool.execute(ddl, [])
        await db_pool.commit()
        try:
            db_pool._tg_phone_lookup_schema = True
        except AttributeError:
            pass


async def get_cached(
    db_pool: Any, phone: str, *, now_ts: float | None = None
) -> dict[str, Any] | None:
    """Return ``{"found": bool, "user": dict|None}`` while the entry is fresh."""
    await ensure_schema(db_pool)
    rows = await db_pool.execute(
        "SELECT found, payload, looked_up_at FROM tg_phone_lookup_cache WHERE phone = ?", [phone]
    )
    if not rows:
        return None
    row = rows[0]
    found = bool(int(row["found"]))
    ttl = CACHE_TTL_SEC if found else NOT_FOUND_TTL_SEC
    now = time.time() if now_ts is None else now_ts
    if now - int(row["looked_up_at"]) > ttl:
        return None
    user = json.loads(row["payload"]) if found and row["payload"] else None
    return {"found": found, "user": user}


async def put_cached(
    db_pool: Any, phone: str, user: dict[str, Any] | None, *, now_ts: float | None = None
) -> None:
    await ensure_schema(db_pool)
    now = int(time.time() if now_ts is None else now_ts)
    payload = json.dumps(user, ensure_ascii=False) if user else None
    await db_pool.execute(
        "INSERT OR REPLACE INTO tg_phone_lookup_cache (phone, found, payload, looked_up_at) "
        "VALUES (?, ?, ?, ?)",
        [phone, 1 if user else 0, payload, now],
    )
    await db_pool.commit()


async def try_take_quota(
    db_pool: Any, daily_limit: int, *, now_ts: float | None = None
) -> bool:
    """Reserve one lookup for today. False once ``daily_limit`` is spent."""
    await ensure_schema(db_pool)
    day = tashkent_day(now_ts)
    async with _LOCK:
        rows = await db_pool.execute("SELECT used FROM tg_phone_lookup_quota WHERE day = ?", [day])
        used = int(rows[0]["used"]) if rows else 0
        if used >= daily_limit:
            return False
        await db_pool.execute(
            "INSERT OR REPLACE INTO tg_phone_lookup_quota (day, used) VALUES (?, ?)", [day, used + 1]
        )
        await db_pool.commit()
    return True
