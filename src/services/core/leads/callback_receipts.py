"""On-host receipts for website callbacks. Never replay a possible external write."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from src.time_utils import get_local_timezone

from . import lead_source

_DB_PATH = Path(__file__).resolve().parents[4] / "data" / "callback_receipts.db"
# Kept in sync with the standalone, isolated backup command by a contract test.
_BACKUP_FOLDER = Path("/home/deploy/oisha-backups/callbacks")
_BACKUP_NAME = re.compile(r"callbacks-\d{4}-\d{2}-\d{2}\.sqlite")
WINDOW = 600
PAGE = 30
_SCHEMA = """
CREATE TABLE IF NOT EXISTS callbacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received INTEGER NOT NULL, phone_hash TEXT NOT NULL, fingerprint TEXT NOT NULL,
    name TEXT, phone TEXT, source TEXT NOT NULL, state TEXT NOT NULL,
    lead_id INTEGER
)"""


def _check_initialization():
    """A missing journal may mean data loss. Only inspect backup names, never open or restore them."""
    try:
        mode = _BACKUP_FOLDER.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(mode):
        raise OSError("Unexpected receipt backup directory")
    try:
        if any(_BACKUP_NAME.fullmatch(p.name) for p in _BACKUP_FOLDER.iterdir()):
            raise OSError("Missing journal with prior receipt history")
    except FileNotFoundError as exc:
        raise OSError("Receipt backup directory changed") from exc


def _file_mode():
    try:
        mode = _DB_PATH.lstat().st_mode
    except FileNotFoundError:
        _check_initialization()
        raise
    if not stat.S_ISREG(mode):
        raise OSError("Unexpected receipt path")
    return mode


def _open(*, create=False):
    try:
        mode = _file_mode()
    except FileNotFoundError:
        if not create:
            raise
        _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        try:
            _DB_PATH.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
        mode = _file_mode()
    if os.name == "posix" and stat.S_IMODE(mode) != 0o600:
        _DB_PATH.chmod(0o600)
    db = sqlite3.connect(_DB_PATH.as_uri() + "?mode=rw", uri=True, timeout=4)
    try:
        db.execute("PRAGMA secure_delete = ON")
        if not create:
            return db
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='callbacks'").fetchone():
            _check_initialization()
        db.execute(_SCHEMA)
        db.execute("CREATE INDEX IF NOT EXISTS callback_recent ON callbacks(phone_hash,received)")
        db.execute("CREATE INDEX IF NOT EXISTS callback_cleanup ON callbacks(state,received)")
    except Exception:
        db.close()
        raise
    return db


def receive(name, phone, tracking, *, local_only=False):
    """Commit before HTTP acceptance. Return an ID only to the single dispatching caller."""
    phone_hash = lead_source.hash_phone(phone)
    raw = json.dumps([phone, name], ensure_ascii=False)
    fingerprint = hashlib.sha256(raw.encode()).hexdigest()
    with closing(_open(create=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM callbacks WHERE state='confirmed' AND received<?", (now - WINDOW,))
        previous = db.execute(
            "SELECT fingerprint FROM callbacks WHERE phone_hash=? AND received>=?",
            (phone_hash, now - WINDOW),
        ).fetchall()
        if any(row[0] == fingerprint for row in previous):
            return None
        # The same phone under another name does not establish identity.
        state = "received" if local_only else "pending"
        if previous:
            state = "overlap"
        inserted = db.execute(
            """INSERT INTO callbacks(received,phone_hash,fingerprint,name,phone,source,state)
               VALUES(?,?,?,?,?,?,?)""",
            (now, phone_hash, fingerprint, name, phone, lead_source.classify(tracking), state),
        )
        return (inserted.lastrowid, fingerprint) if state == "pending" else None


def record_result(receipt, outcome):
    """Only a task read back against the same deal can release the contact details."""
    value = outcome.get("lead_id")
    lead = value if type(value) is int and value > 0 else None
    state = "unknown"
    if lead:
        state = "confirmed" if outcome.get("task") is True else "task_unknown"
    elif outcome.get("hold") == "ambiguous_phone":
        state = "ambiguous"
    with closing(_open()) as db, db:
        result = db.execute(
            """UPDATE callbacks SET state=?,lead_id=?,
                      name=CASE WHEN ?='confirmed' THEN NULL ELSE name END,
                      phone=CASE WHEN ?='confirmed' THEN NULL ELSE phone END
               WHERE id=? AND fingerprint=? AND state='pending'""",
            (state, lead, state, state, *receipt),
        )
        if result.rowcount != 1:
            raise RuntimeError("Callback receipt state changed")


def reader():
    _file_mode()
    db = sqlite3.connect(_DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        # An empty or unrelated database cannot prove that a seller has no requests.
        db.execute("SELECT id,phone_hash,state FROM callbacks LIMIT 0")
    except sqlite3.Error:
        db.close()
        raise
    return db


def phone_variants(number: str) -> list[str]:
    """Include old dialling prefixes when comparing a canonical number to stored receipts."""
    raw = number[2:] if number.startswith("00") and len(number) >= 12 else number
    variants = [raw, "00" + raw]
    if raw.startswith("998") and len(raw) == 12:
        variants.extend(("0" + raw, "8" + raw))
    return variants


def phone_hashes(number: str) -> list[str]:
    return [lead_source.hash_phone(n) for n in phone_variants(number)]


def has_unresolved_number(db, number: str, *, seller_key: str | None) -> bool:
    """Only return existence. An authorized owner passes None, a seller passes their roster key."""
    values = json.dumps(phone_hashes(number))
    if seller_key is None:
        return db.execute(
            """SELECT 1 FROM callbacks WHERE state!='confirmed'
               AND phone_hash IN (SELECT value FROM json_each(?)) LIMIT 1""", (values,),
        ).fetchone() is not None
    if not seller_key or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='callback_assignments'"
    ).fetchone():
        return False
    return db.execute(
        """SELECT 1 FROM callbacks c WHERE c.state='received'
           AND c.phone_hash IN (SELECT value FROM json_each(?))
           AND (SELECT a.seller_key FROM callback_assignments a
                WHERE a.receipt_id=c.id ORDER BY a.version DESC LIMIT 1)=? LIMIT 1""",
        (values, seller_key),
    ).fetchone() is not None


def format_time(timestamp):
    return datetime.fromtimestamp(timestamp, get_local_timezone()).strftime("%d.%m.%Y %H:%M")


def review(before=None, *, related=None):
    """Read-only owner view. A missing store is distinct from an empty queue."""
    from .callback_assignments import annotate

    try:
        db = reader()
    except FileNotFoundError:
        return None
    with closing(db):
        db.execute("BEGIN")
        rows = db.execute(
            """SELECT c.id,c.received,c.name,c.phone,c.source,c.state,c.lead_id,c.fingerprint,
                      EXISTS (SELECT 1 FROM callbacks other
                              WHERE other.phone_hash=c.phone_hash AND c.phone_hash!=''
                              AND other.state!='confirmed' AND other.id!=c.id) AS repeated
               FROM callbacks c
               WHERE c.state!='confirmed' AND c.id<?
               AND (? IS NULL OR c.phone_hash=(
                    SELECT phone_hash FROM callbacks
                    WHERE id=? AND state!='confirmed' AND phone_hash!=''))
               ORDER BY c.id DESC LIMIT ?""",
            (before if before is not None else 2**63 - 1, related, related, PAGE + 1),
        ).fetchall()
        items = [dict(row) for row in rows[:PAGE]]
        for item in items:
            annotate(db, item)
    now = int(time.time())
    for item in items:
        if item["state"] == "pending" and now - item["received"] >= 180:
            item["state"] = "unknown"
        item["time"] = format_time(item.pop("received"))
        item["source"] = lead_source.LABELS.get(item["source"], "Noaniq")
    return {"items": items, "next": items[-1]["id"] if len(rows) > PAGE else None}
