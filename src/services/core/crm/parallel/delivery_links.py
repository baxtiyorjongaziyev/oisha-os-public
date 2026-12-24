"""Read-only comparison of active Meta delivery checkpoints with the local CRM mirror."""
from __future__ import annotations

import asyncio
import json
import time
from collections import Counter, defaultdict
from datetime import datetime

from . import delivery_notes, phone_guard
from .lead_identity import LINK_STATUS
from .storage import SQLiteMirror

_CATEGORIES = (
    "matched", "missing_key", "other_key", "other_deal", "multiple", "missing", "deleted",
    "unconfirmed", "invalid", "conflict", "awaiting_sync",
)


class ComparisonUnavailable(RuntimeError):
    """The sources could not establish a stable, complete comparison."""


def _active():
    from src.services.core.instagram import leadgen_delivery, leadgen_history

    with leadgen_history.open_ledger(leadgen_delivery._DB_PATH, read_only=True) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = db.execute(
            """SELECT leadgen_id,lead_id,amocrm_ok,updated_at,
                      CASE WHEN typeof(telegram_ok)='integer' THEN telegram_ok END,
                      CASE WHEN typeof(sheets_ok)='integer' THEN sheets_ok END,
                      CASE WHEN typeof(retries)='integer' THEN retries END,
                      CASE WHEN last_error COLLATE BINARY='historical_oct24_skipped' THEN 1 ELSE 0 END
               FROM deliveries ORDER BY leadgen_id"""
        ).fetchall()
        reserved = {}
        if "meta_crm_receipts" in tables:
            reserved = dict(db.execute(
                """SELECT r.leadgen_id,r.lead_id FROM meta_crm_receipts r
                   JOIN deliveries d ON d.leadgen_id=r.leadgen_id WHERE r.lead_id IS NOT NULL"""
            ))
        archived = {}
        if "deliveries_archive" in tables:
            for mid, target, confirmed in db.execute(
                """SELECT a.leadgen_id,a.lead_id,a.amocrm_ok FROM deliveries_archive a
                   JOIN deliveries d ON d.leadgen_id=a.leadgen_id"""
            ):
                if mid in archived:
                    raise ComparisonUnavailable
                archived[mid] = (target, confirmed)
        return rows, reserved, archived


# Keep the full payload in SQLite. Return the typed identity check and only the
# field carrying the Meta event key. The outer count detects truncated reads.
_PROJECT = """
WITH projected AS (
  SELECT l.id, {identity} AS state,
         CASE WHEN json_valid(l.payload) THEN
           CASE WHEN COALESCE(json_type(l.payload,'$.custom_fields_values'),'null')='null' THEN '[]'
                WHEN json_type(l.payload,'$.custom_fields_values')='array' THEN (
                  SELECT CASE WHEN COUNT(*) FILTER (WHERE CASE
                      WHEN f.type!='object' THEN 1
                      WHEN json_type(f.value,'$.field_id') IS NOT 'integer' THEN 1
                      ELSE json_extract(f.value,'$.field_id')<=0 END) > 0 THEN NULL
                    ELSE json_group_array(json(f.value)) FILTER (
                      WHERE CASE WHEN f.type='object' THEN json_extract(f.value,'$.field_id')=? END)
                    END
                  FROM json_each(l.payload,'$.custom_fields_values') f
                ) END
         END AS fields
  FROM parallel_crm_entities l WHERE l.kind='leads'
)
SELECT p.id,p.state,p.fields,s.total FROM (SELECT COUNT(*) AS total FROM projected) s
LEFT JOIN projected p ON 1=1
"""
_PROJECTION = _PROJECT.format(identity=LINK_STATUS)


def _keys(fields, field_id):
    found = set()
    if fields is None:
        raise ComparisonUnavailable
    for field in json.loads(fields):
        if type(field.get("field_id")) is not int or field["field_id"] != field_id:
            raise ComparisonUnavailable
        values = field.get("values")
        if not isinstance(values, list):
            raise ComparisonUnavailable
        for item in values:
            raw = item["value"]
            if type(raw) not in (str, int):
                raise ComparisonUnavailable
            if key := str(raw).strip():
                found.add(key)
    return found


async def _index(store):
    from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID

    rows = await store.sql(_PROJECTION, [FIELD_META_LEAD_ID])
    if not rows or len(rows) != max(1, rows[0]["total"]):
        raise ComparisonUnavailable
    live, deleted, targets = {}, set(), defaultdict(set)
    for row in rows:
        if not row["total"]:
            continue
        lid = row["id"]
        if row["state"] == "deleted":
            deleted.add(lid)
        elif row["state"] == "matched":
            live[lid] = _keys(row["fields"], FIELD_META_LEAD_ID)
            for key in live[lid]:
                targets[key].add(lid)
        else:
            raise ComparisonUnavailable
    if len(live) + len(deleted) != rows[0]["total"]:
        raise ComparisonUnavailable
    return live, deleted, targets


def _timestamp(updated):
    if not isinstance(updated, str) or len(updated) < 19 or updated[10] not in ("T", " "):
        return None
    try:
        # The writer uses local datetime.now().isoformat() on the same host.
        stamp = datetime.fromisoformat(updated).timestamp()
        return stamp if stamp > 0 else None
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def _channels(rows, categories):
    """Active flags only. Neither a missing flag nor the counter proves a failed send."""
    from src.services.core.instagram.leadgen_delivery import RETRY_LIMIT

    states = {(1, 1): "both", (1, 0): "telegram_only", (0, 1): "sheets_only", (0, 0): "neither"}
    counts = dict(both=0, telegram_only=0, sheets_only=0, neither=0, unknown=0,
                  at_limit=0, history_paused=0, retry_unknown=0, retry_limit=RETRY_LIMIT, matched_gaps=0)
    updates = []
    now = time.time()
    for row, category in zip(rows, categories, strict=True):
        tg, sheets, retries, paused = row[4:]
        state = states.get((tg, sheets), "unknown")
        counts[state] += 1
        if state in ("unknown", "both"):
            continue
        if category == "matched":
            counts["matched_gaps"] += 1
        if retries is None or retries < 0:
            counts["retry_unknown"] += 1
        elif retries >= RETRY_LIMIT:
            # The 2026-11-16 repair set the retry counter deliberately to prevent
            # a historical Telegram replay. The counter is not a send count.
            historical = (paused and state == "sheets_only"
                          and category not in ("unconfirmed", "invalid", "conflict"))
            counts["history_paused" if historical else "at_limit"] += 1
        stamp = _timestamp(row[3])
        updates.append(int(stamp) if stamp is not None and 1 <= stamp <= now else None)
    valid = updates and None not in updates
    return dict(counts, oldest_update=min(updates) if valid else None,
                latest_update=max(updates) if valid else None)


def _classify(record, reserved, archived, index, cursor):
    mid, lid, ok, updated = record[:4]
    if type(ok) is not int or ok not in (0, 1):
        return "invalid"
    if not ok:
        return "unconfirmed"
    if (type(lid) is not int or lid <= 0 or not isinstance(mid, str)
            or not mid.isascii() or not mid.isdigit()):
        return "invalid"
    if mid in reserved and (type(reserved[mid]) is not int or reserved[mid] != lid):
        return "conflict"
    if mid in archived:
        target, complete = archived[mid]
        if type(target) is not int or type(complete) is not int or (target, complete) != (lid, 1):
            return "conflict"
    stamp = _timestamp(updated)
    if stamp is None:
        return "invalid"
    if cursor <= stamp:
        return "awaiting_sync"
    live, deleted, targets = index
    hits = targets.get(mid)
    if hits:
        if len(hits) > 1:
            return "multiple"
        return "matched" if lid in hits else "other_deal"
    if lid not in live:
        return "deleted" if lid in deleted else "missing"
    return "other_key" if live[lid] else "missing_key"


async def compare(store):
    """Both sources must stay stable. Only aggregate counts and the coverage time leave here."""
    if not isinstance(getattr(store, "pool", None), SQLiteMirror):
        raise ComparisonUnavailable
    before = await phone_guard.checkpoint(store)
    if before is None or type(before.get("cursor_leads")) is not int:
        raise ComparisonUnavailable
    active = await asyncio.to_thread(_active)
    index = await _index(store)
    rows, reserved, archived = active
    cursor = before["cursor_leads"]
    counts = dict.fromkeys(_CATEGORIES, 0)
    referenced = Counter()
    eligible, categories = [], []
    for row in rows:
        category = _classify(row, reserved, archived, index, cursor)
        counts[category] += 1
        categories.append(category)
        if category not in ("invalid", "unconfirmed", "conflict"):
            referenced[row[1]] += 1
            if category != "awaiting_sync" and row[1] in index[0]:
                eligible.append((row[0], row[1], row[3]))
    notes = await delivery_notes.summary(store, eligible, index[0])
    if active != await asyncio.to_thread(_active) or before != await phone_guard.checkpoint(store):
        raise ComparisonUnavailable
    return dict(counts, total=len(rows), shared_targets=sum(n > 1 for n in referenced.values()),
                covered_until=cursor, notes=notes, channels=_channels(rows, categories))
