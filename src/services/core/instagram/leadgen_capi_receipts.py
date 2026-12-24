"""Single-writer Lead receipts for verified local CRM intake during SQL quota blocks.

An ordinary queue entry is never proof that Meta did not receive an event.
Only a new checkpoint can opt in. Legacy imports retain their original authority.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone

from . import leadgen_delivery as delivery
from .leadgen_history import PRODUCTION, open_ledger

_SCHEMA = """CREATE TABLE IF NOT EXISTS capi_local_leads (
    leadgen_id TEXT PRIMARY KEY, lead_id INTEGER NOT NULL, event_time INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('ready','sending','failed','sent','uncertain')),
    updated_at INTEGER NOT NULL)"""


def _exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _evidence(db, mid, lid):
    if not _exists(db, "meta_crm_receipts"):
        return None
    if _exists(db, "deliveries_archive") and db.execute(
        "SELECT 1 FROM deliveries_archive WHERE leadgen_id=?", (mid,)
    ).fetchone():
        return False
    if not db.execute("SELECT 1 FROM meta_crm_receipts WHERE leadgen_id=?", (mid,)).fetchone():
        return None
    if type(lid) is not int or lid <= 0:
        return False
    return bool(db.execute(
        """SELECT 1 FROM meta_crm_receipts r JOIN deliveries d USING(leadgen_id)
           JOIN capi_lead_queue q USING(leadgen_id)
           WHERE r.leadgen_id=? AND r.lead_id=? AND r.lead_id=d.lead_id AND q.lead_id=d.lead_id
           AND d.amocrm_ok=1 AND ((r.phase IN ('note_post','deal_ok')
           AND typeof(r.contact_id)='integer' AND r.contact_id>0)
           OR r.phase='repeat_post')""", (mid, lid),
    ).fetchone())


def register(db, mid, lid, event_time):
    """Caller already owns the transaction creating the first intent."""
    if not _evidence(db, mid, lid) or type(event_time) is not int or event_time <= 0:
        return False
    from ..marketing.meta_capi import _config
    from ..marketing.meta_capi_store import target

    if _exists(db, "capi_events") and db.execute(
        "SELECT 1 FROM capi_events WHERE leadgen_id=? AND event_name='Lead'", (mid,)
    ).fetchone():
        return False
    db.execute(_SCHEMA)
    db.execute("CREATE TABLE IF NOT EXISTS capi_lead_targets "
               "(leadgen_id TEXT PRIMARY KEY,dataset TEXT NOT NULL,mode TEXT NOT NULL)")
    inserted = db.execute(
        "INSERT OR IGNORE INTO capi_local_leads VALUES(?,?,?,'ready',?)",
        (mid, lid, event_time, int(time.time())),
    ).rowcount == 1
    if inserted:
        db.execute("INSERT INTO capi_lead_targets VALUES (?,?,?)", (mid, *target(_config())))
    return inserted


def _lookup(db, mid):
    if not _exists(db, "capi_local_leads"):
        return None
    return db.execute(
        "SELECT lead_id,event_time,state FROM capi_local_leads WHERE leadgen_id=?", (mid,)
    ).fetchone()


def status(mid):
    with open_ledger(delivery._DB_PATH, read_only=True) as db:
        record = _lookup(db, mid)
        return record[2] if record else None


def recent():
    """Return bounded CRM history without creating the ledger or exposing payloads."""
    path = delivery._DB_PATH
    if path.absolute() != PRODUCTION and not path.exists():
        return []
    with open_ledger(path, read_only=True) as db:
        if not _exists(db, "capi_local_leads"):
            return []
        rows = db.execute(
            "SELECT leadgen_id,lead_id,state,updated_at FROM capi_local_leads "
            "ORDER BY updated_at DESC, rowid DESC LIMIT 100"
        ).fetchall()
    records = []
    for mid, lid, state, updated in rows:
        stamp = datetime.fromtimestamp(updated, tz=timezone.utc).isoformat(timespec="microseconds")
        records.append({
            "leadgen_id": mid, "amo_lead_id": lid, "event_name": "Lead",
            "status": "queued" if state == "ready" else state, "updated_at": stamp,
            "manual_retry": False,  # The delivery worker owns retries and their backoff.
            "sent_at": stamp if state == "sent" else None,
        })
    return records


def claim(mid, lid, target):
    """Return None only for legacy ownership. Never steal an interrupted POST."""
    with open_ledger(delivery._DB_PATH) as db:
        db.execute("BEGIN IMMEDIATE")
        row = _lookup(db, mid)
        if row is None:
            if _evidence(db, mid, lid) is False:
                return "conflict", None
            return None
        if row[0] != lid:
            return "conflict", None
        pinned = _exists(db, "capi_lead_targets") and db.execute(
            "SELECT dataset,mode FROM capi_lead_targets WHERE leadgen_id=?", (mid,)
        ).fetchone()
        if (pinned and tuple(pinned) != target) or (not pinned and row[2] != "sent"):
            return "target_mismatch", None
        if row[2] not in ("ready", "failed"):
            return row[2], None
        if not _evidence(db, mid, lid):
            return "conflict", None
        db.execute(
            "UPDATE capi_local_leads SET state='sending',updated_at=? WHERE leadgen_id=?",
            (int(time.time()), mid),
        )
        return "claimed", row[1]


def finish(mid, lid, result):
    """An explicit rejection allows retry. Unknown outcomes stay fenced."""
    state = "uncertain"
    if result["ok"]:
        state = "sent"
    elif str(result.get("error", "")).startswith("HTTP 4"):
        state = "failed"
    with open_ledger(delivery._DB_PATH) as db:
        changed = db.execute(
            """UPDATE capi_local_leads SET state=?,updated_at=?
               WHERE leadgen_id=? AND lead_id=? AND state='sending'""",
            (state, int(time.time()), mid, lid),
        )
        if changed.rowcount != 1:
            raise sqlite3.IntegrityError("Lost Lead dispatch reservation")
        if state == "sent":
            db.execute("DELETE FROM capi_lead_queue WHERE leadgen_id=? AND lead_id=?", (mid, lid))
    return state
