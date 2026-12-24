"""CRM conversion receipts shared by the poller, API and Telegram callbacks."""
from __future__ import annotations

import asyncio
import datetime
import uuid

from . import capi_ledger

_CREATE = (
    "CREATE TABLE IF NOT EXISTS capi_events ("
    "leadgen_id TEXT NOT NULL, event_name TEXT NOT NULL, amo_lead_id INTEGER, "
    "source TEXT DEFAULT '', status TEXT NOT NULL, error TEXT DEFAULT '', "
    "updated_at TEXT NOT NULL, sent_at TEXT, "
    "dataset_id TEXT, mode TEXT, event_time INTEGER, amount REAL, lease TEXT, "
    "attempts INTEGER NOT NULL DEFAULT 0, next_attempt TEXT, "
    "PRIMARY KEY (leadgen_id, event_name))"
)
_STALE_PENDING = datetime.timedelta(minutes=10)
_table_ready = False


def _pool():
    return capi_ledger.pool


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def target(cfg):
    return cfg["dataset_id"], "test" if cfg.get("test_code") else "live"


async def ensure_table() -> None:
    await _pool().execute(_CREATE)


def queue_lead(conn, leadgen_id, lead_id, event_time):
    """Bind the original timestamp and destination in the CRM checkpoint transaction."""
    from .meta_capi import _config
    dataset, mode = target(_config())
    now = _now()
    conn.execute(_CREATE)
    conn.execute(
        "INSERT INTO capi_events (leadgen_id,event_name,amo_lead_id,status,source,"
        "updated_at,dataset_id,mode,event_time) VALUES (?, 'Lead', ?, 'queued', "
        "'leadgen_router', ?, ?, ?, ?) ON CONFLICT(leadgen_id,event_name) DO NOTHING",
        (str(leadgen_id), lead_id, now.isoformat(), dataset, mode, event_time or int(now.timestamp())),
    )


async def reserve(mid, name, lid, source, cfg, amount=None, event_time=None):
    """First observation fixes the event time, amount and destination across retries."""
    await ensure_table()
    now = _now()
    dataset, mode = target(cfg)
    # Never synthesize a time or target for an unbound pre-cutover Lead.
    if name == "Lead" and capi_ledger.protected():
        bound = await _pool().execute(
            "SELECT 1 FROM capi_events WHERE leadgen_id=? AND event_name='Lead'", [str(mid)],
        )
        if not bound:
            return None
    rows = await _pool().execute(
        """INSERT INTO capi_events (leadgen_id,event_name,amo_lead_id,source,status,
               updated_at,dataset_id,mode,event_time,amount,lease,attempts)
           VALUES (?,?,?,?,'pending',?,?,?,?,?,?,1)
           ON CONFLICT(leadgen_id,event_name) DO UPDATE SET
               status='pending',error='',updated_at=excluded.updated_at,lease=excluded.lease,
               attempts=capi_events.attempts+1,source=excluded.source,
               amount=COALESCE(capi_events.amount,excluded.amount),
               amo_lead_id=COALESCE(capi_events.amo_lead_id,excluded.amo_lead_id)
           WHERE capi_events.dataset_id=excluded.dataset_id AND capi_events.mode=excluded.mode
             AND capi_events.event_time > 0
             AND (capi_events.amo_lead_id IS NULL OR excluded.amo_lead_id IS NULL
                  OR capi_events.amo_lead_id=excluded.amo_lead_id)
             AND (capi_events.status IN ('queued','failed')
                  OR (capi_events.status='pending' AND capi_events.updated_at<?))
           RETURNING lease,event_time,amount,attempts""",
        [str(mid), name, lid, source, now.isoformat(), dataset, mode, event_time or int(now.timestamp()),
         amount, uuid.uuid4().hex, (now - _STALE_PENDING).isoformat()],
    )
    await _pool().commit()
    return rows[0] if rows else None


async def claim_event(leadgen_id, event_name, amo_lead_id=None, source="", *, cfg=None, amount=None, event_time=None):
    from .meta_capi import _config
    return await reserve(leadgen_id, event_name, amo_lead_id, source, cfg or _config(), amount, event_time)


async def mark_result(leadgen_id, event_name, ok, error="", *, claim=None):
    now = _now()
    lease = claim["lease"] if claim else None
    delay = min(3600, 30 * 2 ** min(claim["attempts"] if claim else 1, 7))
    after = (now + datetime.timedelta(seconds=delay)).isoformat()
    status = "sent" if ok else ("expired" if error == "event_expired" else "failed")
    rows = await _pool().execute(
        """UPDATE capi_events SET status=?, error=?, updated_at=?, sent_at=?, next_attempt=?
           WHERE leadgen_id=? AND event_name=? AND status='pending'
             AND (lease=? OR ? IS NULL) RETURNING leadgen_id""",
        [status, error[:100], now.isoformat(), now.isoformat() if ok else None, after,
         str(leadgen_id), event_name, lease, lease],
    )
    await _pool().commit()
    return bool(rows)


async def get_event_status(leadgen_id: str, event_name: str, *, cfg=None, lead_id=None) -> str | None:
    if event_name == "Lead":
        from ..instagram.leadgen_capi_receipts import status
        local = await asyncio.to_thread(status, str(leadgen_id))
        if local is not None:
            return local
    await ensure_table()
    rows = await _pool().execute(
        "SELECT status,dataset_id,mode,amo_lead_id FROM capi_events WHERE leadgen_id = ? AND event_name = ?",
        [str(leadgen_id), event_name],
    )
    if not rows:
        return None
    row = rows[0]
    if lead_id is not None and row["amo_lead_id"] not in (None, lead_id):
        return "lead_mismatch"
    if cfg is not None and target(cfg) != (row["dataset_id"], row["mode"]):
        if row["status"] == "sent" and row["dataset_id"] is None and row["mode"] is None:
            return "historical_sent"
        return "target_mismatch"
    return str(row["status"])


async def due_outcomes(cfg):
    """Keep opt-in CRM outcomes and Lead Ads with their dedicated producers."""
    await ensure_table()
    now = _now()
    return await _pool().execute(
        """SELECT leadgen_id,event_name,amo_lead_id,amount,source FROM capi_events
           WHERE dataset_id=? AND mode=? AND event_name IN ('QualifiedLead','Purchase')
             AND ((status='failed' AND next_attempt<=?) OR (status='pending' AND updated_at<?))
           ORDER BY updated_at LIMIT 10""",
        [*target(cfg), now.isoformat(), (now - _STALE_PENDING).isoformat()],
    )
