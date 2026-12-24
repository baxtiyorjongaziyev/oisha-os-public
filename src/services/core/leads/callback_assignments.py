"""Reversible, explicit handoffs. Receipt state and external delivery are never modified."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing

from src.services.core.leads import callback_outcomes as outcomes
from src.services.core.leads import callback_receipts as receipts
from src.services.core.leads import callback_request, callback_roster

_SCHEMA = """
CREATE TABLE IF NOT EXISTS callback_assignments (
    receipt_id INTEGER NOT NULL REFERENCES callbacks(id),
    version INTEGER NOT NULL CHECK(version>0),
    seller_key TEXT,
    actor TEXT NOT NULL,
    changed_at INTEGER NOT NULL,
    PRIMARY KEY(receipt_id, version)
)
"""
_LATEST = """
    SELECT a.seller_key, a.version, a.changed_at FROM callback_assignments a
    WHERE a.receipt_id=? ORDER BY a.version DESC LIMIT 1
"""


class Conflict(Exception):
    """The receipt, owner selection or eligible seller changed."""


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='callback_assignments'").fetchone()


def _stamp(item):
    values = [item["id"], item["received"], item["fingerprint"], item["state"]]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _current(db, receipt_id):
    if not _exists(db):
        return None, 0, 0
    return db.execute(_LATEST, (receipt_id,)).fetchone() or (None, 0, 0)


def annotate(db, item):
    """Owner only. Called inside the same read transaction as the review page."""
    item["stamp"] = _stamp(item)
    item.pop("fingerprint")
    item["assigned"], item["version"], changed = _current(db, item["id"])
    item["compare_after"] = max(changed, item["received"])
    item["result"] = outcomes.owner_status(db, item["id"], item["version"])


def _unique(db, row):
    phone = row["phone"]
    try:
        if callback_request.normalize_phone(phone) != phone:
            return False
    except callback_request.InvalidPhoneError:
        return False
    hashes = receipts.phone_hashes(phone[1:])
    return row["phone_hash"] == hashes[0] and not db.execute(
        """SELECT 1 FROM callbacks WHERE phone_hash IN (SELECT value FROM json_each(?))
           AND id!=? AND state!='confirmed' LIMIT 1""",
        (json.dumps(hashes), row["id"]),
    ).fetchone()


def _candidate(db, receipt_id, version, stamp, assigning):
    row = db.execute(
        """SELECT id,received,phone,phone_hash,fingerprint,state FROM callbacks
           WHERE id=? AND state='received' AND phone IS NOT NULL""", (receipt_id,),
    ).fetchone()
    if row is None or stamp != _stamp(row):
        raise Conflict
    previous, actual, _ = _current(db, receipt_id)
    if actual != version or assigning != (previous is None):
        raise Conflict
    if assigning and not _unique(db, row):
        raise Conflict
    return row["phone"], row["received"]


def candidate(receipt_id, version, stamp):
    with closing(receipts.reader()) as db:
        db.execute("BEGIN")
        return _candidate(db, receipt_id, version, stamp, True)


def change(receipt_id, version, stamp, seller_key, actor):
    """Check the receipt again after the asynchronous mirror read and serialize writers."""
    with closing(receipts._open()) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        _candidate(db, receipt_id, version, stamp, seller_key is not None)
        if seller_key is not None and seller_key not in callback_roster.directory():
            raise Conflict
        db.execute(_SCHEMA)
        db.execute(
            """INSERT INTO callback_assignments(receipt_id,version,seller_key,actor,changed_at)
               VALUES(?,?,?,?,?)""",
            (receipt_id, version + 1, seller_key, hashlib.sha256(actor.encode()).hexdigest(), int(time.time())),
        )
        db.commit()
        if _current(db, receipt_id)[:2] != (seller_key, version + 1):
            raise Conflict


def inbox(subject: str, page: int):
    """Filter by current identity in SQL, without emitting global receipt IDs or other owners."""
    key = outcomes.active_seller(subject).key
    try:
        db = receipts.reader()
    except FileNotFoundError:
        return None
    with closing(db):
        db.execute("BEGIN")
        if not _exists(db):
            return None
        rows = db.execute(
            """SELECT c.name,c.phone,c.received,c.fingerprint,a.receipt_id,a.version,a.changed_at,a.seller_key
               FROM callback_assignments a
               JOIN callbacks c ON c.id=a.receipt_id
               WHERE a.seller_key=? AND c.state='received'
               AND a.version=(SELECT MAX(b.version) FROM callback_assignments b WHERE b.receipt_id=a.receipt_id)
               ORDER BY a.changed_at DESC,a.receipt_id DESC LIMIT ? OFFSET ?""",
            (key, receipts.PAGE + 1, (page - 1) * receipts.PAGE),
        ).fetchall()
        items = [outcomes.seller_item(db, row) for row in rows[:receipts.PAGE]]
    return {"items": items, "more": len(rows) > receipts.PAGE}
