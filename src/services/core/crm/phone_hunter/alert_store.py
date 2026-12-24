"""Persistent state store for seller missing-phone prompts and resolutions."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("OishaPhoneAlertStore")

_SCHEMA_LOCK = asyncio.Lock()
DEFAULT_REMIND_COOLDOWN_SEC = 24 * 3600
DEFAULT_PROMPT_LEASE_SEC = 300
AMBIGUOUS_SEND_BACKOFF_SEC = 3600
DEFAULT_PROMPT_HISTORY_RETENTION_SEC = 30 * 86400

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS missing_phone_alerts (
        lead_id INTEGER PRIMARY KEY,
        lead_name TEXT NOT NULL,
        seller_key TEXT NOT NULL,
        tg_chat_id INTEGER,
        tg_topic_id INTEGER,
        prompt_msg_id INTEGER,
        tg_username TEXT,
        task_created INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        reminded_at INTEGER NOT NULL DEFAULT 0,
        resolved_phone TEXT,
        prompt_claim_token TEXT,
        prompt_claim_until INTEGER NOT NULL DEFAULT 0,
        reply_claim_token TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_missing_phone_prompt ON missing_phone_alerts(tg_chat_id, prompt_msg_id)",
    """CREATE TABLE IF NOT EXISTS missing_phone_prompt_msgs (
        tg_chat_id INTEGER NOT NULL,
        prompt_msg_id INTEGER NOT NULL,
        lead_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        PRIMARY KEY (tg_chat_id, prompt_msg_id)
    )""",
]

_COLUMN_MIGRATIONS = (
    ("prompt_claim_token", "ALTER TABLE missing_phone_alerts ADD COLUMN prompt_claim_token TEXT"),
    ("prompt_claim_until", "ALTER TABLE missing_phone_alerts ADD COLUMN prompt_claim_until INTEGER NOT NULL DEFAULT 0"),
    ("reply_claim_token", "ALTER TABLE missing_phone_alerts ADD COLUMN reply_claim_token TEXT"),
)


def _schema_sig(db_pool: Any) -> Tuple[Any, int, int]:
    return (
        getattr(db_pool, "url", None),
        id(getattr(db_pool, "_connection", None)),
        id(getattr(db_pool, "conn", None)),
    )


async def ensure_alert_schema(db_pool: Any) -> None:
    if db_pool is None or getattr(db_pool, "_missing_phone_schema_sig", None) == _schema_sig(db_pool):
        return
    async with _SCHEMA_LOCK:
        if getattr(db_pool, "_missing_phone_schema_sig", None) == _schema_sig(db_pool):
            return
        for ddl in _SCHEMA:
            await db_pool.execute(ddl, [])
        cols = await db_pool.execute("PRAGMA table_info(missing_phone_alerts)", [])
        if cols:
            existing = {str(r.get("name") or "") for r in cols if isinstance(r, dict)}
            for col_name, alter_sql in _COLUMN_MIGRATIONS:
                if col_name not in existing:
                    try:
                        await db_pool.execute(alter_sql, [])
                    except Exception as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise
        await db_pool.commit()
        try:
            setattr(db_pool, "_missing_phone_schema_sig", _schema_sig(db_pool))
        except AttributeError:
            pass


async def get_alert_row(db_pool: Any, lead_id: int) -> Optional[Dict[str, Any]]:
    if db_pool is None:
        return None
    await ensure_alert_schema(db_pool)
    rows = await db_pool.execute("SELECT * FROM missing_phone_alerts WHERE lead_id = ?", [int(lead_id)])
    return dict(rows[0]) if rows else None


async def pending_alert_lead_ids(
    db_pool: Any, *, now_ts: Optional[int] = None, stale_sec: int = 120
) -> set[int]:
    if db_pool is None:
        return set()
    await ensure_alert_schema(db_pool)
    cutoff = int(now_ts if now_ts is not None else time.time()) - int(stale_sec)
    rows = await db_pool.execute(
        "SELECT lead_id FROM missing_phone_alerts WHERE status = 'pending' OR (status = 'claiming' AND updated_at <= ?)",
        [cutoff],
    )
    return {int(r["lead_id"]) for r in rows}


async def try_claim_prompt_lease(
    db_pool: Any, *, lead_id: int, lead_name: str, seller_key: str, tg_chat_id: int,
    tg_topic_id: Optional[int], tg_username: str = "", now_ts: Optional[int] = None,
    cooldown_sec: int = DEFAULT_REMIND_COOLDOWN_SEC, lease_sec: int = DEFAULT_PROMPT_LEASE_SEC, stale_sec: int = 120,
) -> Optional[str]:
    """Atomically claim a short in-flight lease before sending; returns claim token or None."""
    token = uuid.uuid4().hex[:16]
    if db_pool is None:
        return token
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    cutoff, lease_until, stale_cutoff = now - int(cooldown_sec), now + int(lease_sec), now - int(stale_sec)
    sql = """INSERT INTO missing_phone_alerts
        (lead_id, lead_name, seller_key, tg_chat_id, tg_topic_id, prompt_msg_id,
         tg_username, task_created, status, reminded_at, prompt_claim_token, prompt_claim_until, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, NULL, ?, 0, 'pending', 0, ?, ?, ?, ?)
        ON CONFLICT(lead_id) DO UPDATE SET
            lead_name = excluded.lead_name, seller_key = excluded.seller_key,
            tg_chat_id = excluded.tg_chat_id, tg_topic_id = excluded.tg_topic_id,
            tg_username = COALESCE(NULLIF(excluded.tg_username, ''), missing_phone_alerts.tg_username),
            status = 'pending', reply_claim_token = NULL,
            reminded_at = CASE WHEN missing_phone_alerts.seller_key != excluded.seller_key
                THEN 0 ELSE missing_phone_alerts.reminded_at END,
            prompt_claim_token = excluded.prompt_claim_token, prompt_claim_until = excluded.prompt_claim_until,
            updated_at = excluded.updated_at
        WHERE (missing_phone_alerts.status = 'pending'
               OR (missing_phone_alerts.status = 'claiming' AND missing_phone_alerts.updated_at <= ?))
          AND COALESCE(missing_phone_alerts.prompt_claim_until, 0) <= ?
          AND (missing_phone_alerts.seller_key != excluded.seller_key
               OR missing_phone_alerts.reminded_at <= 0 OR missing_phone_alerts.reminded_at <= ?)
        RETURNING prompt_claim_token"""
    topic_val = int(tg_topic_id) if tg_topic_id is not None else None
    rows = await db_pool.execute(
        sql,
        [int(lead_id), str(lead_name or ""), seller_key, int(tg_chat_id), topic_val, str(tg_username or ""), token, lease_until, now, now, stale_cutoff, now, cutoff],
    )
    await db_pool.commit()
    return str(rows[0].get("prompt_claim_token") or token) if rows else None


async def try_claim_prompt_slot(db_pool: Any, **kwargs: Any) -> bool:
    """Boolean wrapper over `try_claim_prompt_lease`."""
    return bool(await try_claim_prompt_lease(db_pool, **kwargs))


async def release_prompt_slot(
    db_pool: Any,
    lead_id: int,
    *,
    claim_token: str = "",
    backoff_sec: int = 0,
    now_ts: Optional[int] = None,
) -> None:
    """Release an in-flight prompt lease (optionally applying backoff on ambiguous failures)."""
    if db_pool is None:
        return
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    next_until = now + int(backoff_sec) if backoff_sec > 0 else 0
    await db_pool.execute(
        """UPDATE missing_phone_alerts
        SET prompt_claim_token = NULL, prompt_claim_until = ?, updated_at = ?
        WHERE lead_id = ? AND status = 'pending' AND (? = '' OR prompt_claim_token = ?)""",
        [next_until, now, int(lead_id), claim_token, claim_token],
    )
    await db_pool.commit()


async def should_remind_seller(
    db_pool: Any,
    lead_id: int,
    *,
    seller_key: str,
    now_ts: Optional[int] = None,
    cooldown_sec: int = DEFAULT_REMIND_COOLDOWN_SEC,
) -> bool:
    row = await get_alert_row(db_pool, lead_id)
    if row is None:
        return True
    if row.get("status") != "pending":
        return False
    now = int(now_ts if now_ts is not None else time.time())
    if int(row.get("prompt_claim_until") or 0) > now:
        return False
    if row.get("seller_key") != seller_key:
        return True
    return (now - int(row.get("reminded_at") or 0)) >= cooldown_sec


async def _save_prompt_msg_map(db_pool: Any, chat_id: int, msg_id: int, lead_id: int, now: int) -> None:
    await db_pool.execute(
        "INSERT OR REPLACE INTO missing_phone_prompt_msgs (tg_chat_id, prompt_msg_id, lead_id, created_at) VALUES (?, ?, ?, ?)",
        [chat_id, msg_id, lead_id, now],
    )
    await db_pool.execute(
        "DELETE FROM missing_phone_prompt_msgs WHERE created_at < ?",
        [now - DEFAULT_PROMPT_HISTORY_RETENTION_SEC],
    )


_SQL_RECORD_PROMPT_CLAIM = """UPDATE missing_phone_alerts SET
    lead_name = ?, seller_key = ?, tg_chat_id = ?, tg_topic_id = ?,
    prompt_msg_id = COALESCE(?, prompt_msg_id),
    tg_username = COALESCE(NULLIF(?, ''), tg_username),
    task_created = CASE WHEN ? = 1 THEN 1 ELSE task_created END,
    status = CASE WHEN status IN ('claiming', 'resolved') THEN status ELSE 'pending' END,
    reminded_at = ?, prompt_claim_token = ?, prompt_claim_until = ?, updated_at = ?
    WHERE lead_id = ? AND prompt_claim_token = ? RETURNING lead_id"""

_SQL_RECORD_PROMPT_UPSERT = """INSERT INTO missing_phone_alerts
    (lead_id, lead_name, seller_key, tg_chat_id, tg_topic_id, prompt_msg_id,
     tg_username, task_created, status, reminded_at, prompt_claim_token, prompt_claim_until, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL, 0, ?, ?)
    ON CONFLICT(lead_id) DO UPDATE SET
        lead_name = excluded.lead_name, seller_key = excluded.seller_key,
        tg_chat_id = excluded.tg_chat_id, tg_topic_id = excluded.tg_topic_id,
        prompt_msg_id = COALESCE(excluded.prompt_msg_id, missing_phone_alerts.prompt_msg_id),
        tg_username = COALESCE(NULLIF(excluded.tg_username, ''), missing_phone_alerts.tg_username),
        task_created = CASE WHEN excluded.task_created = 1 THEN 1 ELSE missing_phone_alerts.task_created END,
        status = CASE WHEN missing_phone_alerts.status IN ('claiming', 'resolved')
            THEN missing_phone_alerts.status ELSE 'pending' END,
        reminded_at = excluded.reminded_at, prompt_claim_token = NULL,
        prompt_claim_until = 0, updated_at = excluded.updated_at
    RETURNING lead_id"""


async def record_seller_prompt(
    db_pool: Any,
    *,
    lead_id: int,
    lead_name: str,
    seller_key: str,
    tg_chat_id: int,
    tg_topic_id: Optional[int],
    prompt_msg_id: Optional[int],
    tg_username: str = "",
    task_created: bool = False,
    now_ts: Optional[int] = None,
    claim_token: str = "",
    keep_lease_sec: int = 0,
) -> bool:
    if db_pool is None:
        return True
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    keep_token = claim_token if keep_lease_sec > 0 and claim_token else None
    keep_until = now + int(keep_lease_sec) if keep_lease_sec > 0 else 0
    topic_val = int(tg_topic_id) if tg_topic_id is not None else None
    msg_val = int(prompt_msg_id) if prompt_msg_id is not None else None
    base = [str(lead_name or ""), seller_key, int(tg_chat_id), topic_val, msg_val, str(tg_username or ""), 1 if task_created else 0]
    if claim_token:
        sql = _SQL_RECORD_PROMPT_CLAIM
        params = base + [now, keep_token, keep_until, now, int(lead_id), claim_token]
    else:
        sql = _SQL_RECORD_PROMPT_UPSERT
        params = [int(lead_id)] + base + [now, now, now]
    rows = await db_pool.execute(sql, params)
    if rows and prompt_msg_id:
        await _save_prompt_msg_map(db_pool, int(tg_chat_id), int(prompt_msg_id), int(lead_id), now)
    await db_pool.commit()
    return bool(rows)


async def mark_task_created(db_pool: Any, lead_id: int) -> None:
    if db_pool is None:
        return
    await db_pool.execute("UPDATE missing_phone_alerts SET task_created = 1 WHERE lead_id = ?", [int(lead_id)])
    await db_pool.commit()


async def find_lead_by_prompt_msg(
    db_pool: Any, tg_chat_id: int, prompt_msg_id: int
) -> Optional[Dict[str, Any]]:
    if db_pool is None or not prompt_msg_id:
        return None
    await ensure_alert_schema(db_pool)
    mapped = await db_pool.execute(
        """SELECT a.* FROM missing_phone_prompt_msgs m
        JOIN missing_phone_alerts a ON a.lead_id = m.lead_id
        WHERE m.tg_chat_id = ? AND m.prompt_msg_id = ?""",
        [int(tg_chat_id), int(prompt_msg_id)],
    )
    if mapped:
        return dict(mapped[0])
    rows = await db_pool.execute(
        "SELECT * FROM missing_phone_alerts WHERE tg_chat_id = ? AND prompt_msg_id = ?",
        [int(tg_chat_id), int(prompt_msg_id)],
    )
    return dict(rows[0]) if rows else None


async def claim_reply_lease(
    db_pool: Any, lead_id: int, *, now_ts: Optional[int] = None, stale_sec: int = 120
) -> Tuple[str, str]:
    """Atomically claim a reply resolution lock; returns `(state, claim_token)`."""
    token = uuid.uuid4().hex[:16]
    if db_pool is None:
        return "claimed", token
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    claimed = await db_pool.execute(
        """INSERT INTO missing_phone_alerts
        (lead_id, lead_name, seller_key, tg_chat_id, tg_topic_id, prompt_msg_id,
         tg_username, task_created, status, reminded_at, reply_claim_token, created_at, updated_at)
        VALUES (?, '', 'direct', NULL, NULL, NULL, '', 0, 'claiming', 0, ?, ?, ?)
        ON CONFLICT(lead_id) DO UPDATE SET
            status = 'claiming', reply_claim_token = excluded.reply_claim_token, updated_at = excluded.updated_at
        WHERE missing_phone_alerts.status = 'pending'
           OR (missing_phone_alerts.status = 'claiming' AND missing_phone_alerts.updated_at <= ?)
        RETURNING reply_claim_token""",
        [int(lead_id), token, now, now, now - int(stale_sec)],
    )
    await db_pool.commit()
    if claimed:
        return "claimed", str(claimed[0].get("reply_claim_token") or token)
    row = await get_alert_row(db_pool, int(lead_id))
    if row is None:
        return "claimed", token
    return ("already_resolved", "") if row.get("status") == "resolved" else ("already_claiming", "")


async def claim_reply_resolution(
    db_pool: Any, lead_id: int, *, now_ts: Optional[int] = None, stale_sec: int = 120
) -> str:
    """Atomically claim a pending alert for reply binding ('claimed' | 'already_resolved' | 'already_claiming')."""
    state, _ = await claim_reply_lease(db_pool, lead_id, now_ts=now_ts, stale_sec=stale_sec)
    return state


async def renew_reply_lease(
    db_pool: Any, lead_id: int, *, claim_token: str, now_ts: Optional[int] = None
) -> bool:
    if db_pool is None or not claim_token:
        return True
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    rows = await db_pool.execute(
        "UPDATE missing_phone_alerts SET updated_at = ? WHERE lead_id = ? AND status = 'claiming' AND reply_claim_token = ? RETURNING lead_id",
        [now, int(lead_id), claim_token],
    )
    await db_pool.commit()
    return bool(rows)


async def release_reply_claim(
    db_pool: Any, lead_id: int, *, claim_token: str = "", now_ts: Optional[int] = None
) -> None:
    if db_pool is None:
        return
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    await db_pool.execute(
        "UPDATE missing_phone_alerts SET status = 'pending', reply_claim_token = NULL, updated_at = ? WHERE lead_id = ? AND status = 'claiming' AND (? = '' OR reply_claim_token = ?)",
        [now, int(lead_id), claim_token, claim_token],
    )
    await db_pool.commit()


async def mark_phone_resolved(
    db_pool: Any, lead_id: int, phone: str, *, claim_token: str = "", now_ts: Optional[int] = None, stale_sec: int = 120
) -> bool:
    if db_pool is None:
        return True
    await ensure_alert_schema(db_pool)
    now = int(now_ts if now_ts is not None else time.time())
    if claim_token:
        sql = """UPDATE missing_phone_alerts SET
            status = 'resolved', resolved_phone = ?, prompt_claim_token = NULL,
            prompt_claim_until = 0, reply_claim_token = NULL, updated_at = ?
            WHERE lead_id = ? AND status = 'claiming' AND reply_claim_token = ? RETURNING lead_id"""
        params = [str(phone or ""), now, int(lead_id), claim_token]
    else:
        sql = """INSERT INTO missing_phone_alerts
            (lead_id, lead_name, seller_key, tg_chat_id, tg_topic_id, prompt_msg_id, tg_username, task_created,
             status, reminded_at, resolved_phone, prompt_claim_token, prompt_claim_until, reply_claim_token, created_at, updated_at)
            VALUES (?, '', 'direct', NULL, NULL, NULL, '', 0, 'resolved', 0, ?, NULL, 0, NULL, ?, ?)
            ON CONFLICT(lead_id) DO UPDATE SET
                status = 'resolved', resolved_phone = excluded.resolved_phone, prompt_claim_token = NULL,
                prompt_claim_until = 0, reply_claim_token = NULL, updated_at = excluded.updated_at
            WHERE missing_phone_alerts.status != 'claiming' OR missing_phone_alerts.updated_at <= ?
            RETURNING lead_id"""
        params = [int(lead_id), str(phone or ""), now, now, now - int(stale_sec)]
    rows = await db_pool.execute(sql, params)
    if rows:
        await db_pool.execute("DELETE FROM missing_phone_prompt_msgs WHERE lead_id = ?", [int(lead_id)])
    await db_pool.commit()
    return bool(rows)
