"""Seller-reported website request status. No dialer, notification, CRM writeback or call metrics."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing

from . import callback_receipts as receipts
from . import callback_roster

LABELS = {
    "reached": "Bogʻlandim",
    "no_answer": "Javob bermadi",
    "retry": "Qayta qoʻngʻiroq qilish kerak",
    "wrong_number": "Raqam xato",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS callback_outcomes (
    receipt_id INTEGER NOT NULL,
    assignment_version INTEGER NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    seller_key TEXT NOT NULL,
    outcome TEXT NOT NULL,
    recorded_at INTEGER NOT NULL,
    seller_name TEXT NOT NULL,
    PRIMARY KEY(receipt_id, assignment_version, revision),
    FOREIGN KEY(receipt_id, assignment_version) REFERENCES callback_assignments(receipt_id, version)
)
"""
# Keep a stale page from writing after a withdrawal, even when the same seller is assigned again.
_CURRENT = """
    SELECT a.receipt_id,a.version,a.changed_at,a.seller_key,c.fingerprint
    FROM callback_assignments a JOIN callbacks c ON c.id=a.receipt_id
    WHERE a.seller_key=? AND c.state='received'
    AND a.version=(SELECT MAX(b.version) FROM callback_assignments b WHERE b.receipt_id=a.receipt_id)
"""


class Stale(Exception):
    """Do not distinguish other sellers, revoked requests and obsolete edits."""


def active_seller(subject):
    for seller in callback_roster.directory().values():
        if seller.subject == subject:
            return seller
    raise PermissionError


def _reference(assignment):
    values = [assignment[k] for k in ("receipt_id", "version", "changed_at", "seller_key", "fingerprint")]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _latest(db, receipt, version=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='callback_outcomes'").fetchone():
        return None
    return db.execute(
        """SELECT assignment_version,revision,seller_key,outcome,recorded_at,seller_name
           FROM callback_outcomes WHERE receipt_id=? AND (? IS NULL OR assignment_version=?)
           ORDER BY assignment_version DESC,revision DESC LIMIT 1""", (receipt, version, version),
    ).fetchone()


def _display(row):
    return {"label": LABELS[row["outcome"]], "time": receipts.format_time(row["recorded_at"])}


def owner_status(db, receipt, version):
    row = _latest(db, receipt)
    if row is None:
        return None
    return {**_display(row), "previous": row["assignment_version"] != version, "author": row["seller_name"]}


def seller_item(db, row):
    last = _latest(db, row["receipt_id"], row["version"])
    if last is not None and last["seller_key"] != row["seller_key"]:
        raise PermissionError
    return {
        "name": row["name"], "phone": row["phone"], "time": receipts.format_time(row["received"]),
        "compare_after": max(row["received"], row["changed_at"]),
        "reference": _reference(row), "revision": last["revision"] if last else 0,
        "result": _display(last) if last else None,
    }


def _target(db, key, reference):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='callback_assignments'").fetchone():
        for row in db.execute(_CURRENT, (key,)):
            if _reference(row) == reference:
                return row
    raise Stale


def record(subject, reference, revision, outcome):
    """Serialize with owner handoffs. Updates are appended only for the same current assignment."""
    if outcome not in LABELS:
        raise ValueError("Invalid outcome")
    try:
        db = receipts._open()
    except FileNotFoundError:
        raise Stale from None
    with closing(db), db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        seller = active_seller(subject)
        key = seller.key
        name = seller.name.strip() if isinstance(seller.name, str) else ""
        if not 1 <= len(name) <= 200:
            raise PermissionError
        row = _target(db, key, reference)
        receipt, version = row["receipt_id"], row["version"]
        last = _latest(db, receipt, version)
        if revision != (last["revision"] if last else 0) or (last and last["seller_key"] != key):
            raise Stale
        if last and last["outcome"] == outcome:
            return revision
        now = int(time.time())
        if now < (last["recorded_at"] if last else row["changed_at"]):
            raise Stale
        db.execute(_SCHEMA)
        db.execute(
            """INSERT INTO callback_outcomes(
                   receipt_id,assignment_version,revision,seller_key,outcome,recorded_at,seller_name
               ) VALUES(?,?,?,?,?,?,?)""", (receipt, version, revision + 1, key, outcome, now, name),
        )
        db.commit()
        saved = _latest(db, receipt, version)
        if not saved or tuple(saved) != (version, revision + 1, key, outcome, now, name):
            raise Stale
        return revision + 1
