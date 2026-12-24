"""Read-only manager reconciliation by exact Meta event ID, never by phone."""
import asyncio
import logging
import time
from datetime import datetime

from . import meta_events, phone_guard
from .storage import SQLiteMirror

logger = logging.getLogger(__name__)

_HUNTER = """
WITH history AS (
    SELECT id,external_id,created_at,changed_at,
           CASE WHEN state IN ('sent','duplicate') AND typeof(lead_id)='integer' AND lead_id>0
                THEN lead_id END AS confirmed
      FROM hunter_candidates
     WHERE source='meta_lead_ads' AND external_id GLOB 'leadgen:?*'
), events AS (
    SELECT external_id,MIN(id) receipt,MAX(id) last_id,MIN(created_at) first_seen,
           MAX(changed_at) last_seen,MIN(confirmed) low,MAX(confirmed) high
      FROM history GROUP BY external_id
)
SELECT sizes.total,e.external_id,e.receipt,e.first_seen,e.last_seen,e.low,e.high,
       CASE WHEN h.error='no_contact_channel' THEN 'no_channel'
            WHEN h.error='event_seen' THEN 'event_seen'
            WHEN h.error='ambiguous_phone' THEN 'ambiguous'
            WHEN h.state='failed' THEN 'failed' ELSE 'pending' END AS reason
  FROM (SELECT COUNT(*) total FROM events) sizes
  LEFT JOIN events e ON 1=1 LEFT JOIN hunter_candidates h ON h.id=e.last_id
"""

async def _history(store):
    from .intake import _hunter_store

    source = await _hunter_store(store)
    rows = await source.sql(_HUNTER)
    if not rows:
        raise ValueError("Missing Hunter coverage")
    events = {r["external_id"]: dict(r) for r in rows if r["external_id"]}
    if len(events) != rows[0]["total"] or len(rows) != max(1, len(events)):
        raise ValueError("Incomplete Hunter history")
    return events


def _archived(db, events):
    targets = {}
    columns = {r[1] for r in db.execute("PRAGMA table_info(deliveries_archive)")}
    if not columns:
        return targets
    query = """SELECT rowid,leadgen_id,lead_id,amocrm_ok,updated_at FROM deliveries_archive"""
    if "archived_at" in columns:
        query = """SELECT rowid,leadgen_id,lead_id,amocrm_ok,COALESCE(NULLIF(updated_at,''),archived_at)
                   FROM deliveries_archive"""
    for ref, mid, lid, crm, updated in db.execute(query):
        key = "leadgen:" + mid
        if crm == 1 and type(lid) is int and lid > 0:
            targets.setdefault(key, set()).add(lid)
            continue
        stamp = int(datetime.fromisoformat(updated).timestamp())
        if key in events:
            events[key]["reason"] = "archive_review"
            events[key]["last_seen"] = max(stamp, events[key]["last_seen"])
        else:
            events[key] = {"receipt": f"A-{ref}", "first_seen": None, "updated_at": stamp,
                           "last_seen": stamp, "reason": "archive_review"}
    return targets


def _confirmed(db, events):
    targets = _archived(db, events)
    for ref, mid, lid, updated in db.execute(
        """SELECT rowid,leadgen_id,lead_id,updated_at FROM deliveries
            WHERE amocrm_ok=1 AND typeof(lead_id)='integer' AND lead_id>0"""
    ):
        key = "leadgen:" + mid
        targets.setdefault(key, set()).add(lid)
        if len(targets[key]) > 1 and key not in events:
            # Delivery timestamps come from datetime.now().isoformat() on this host.
            stamp = int(datetime.fromisoformat(updated).timestamp())
            events[key] = {"receipt": f"D-{ref}", "first_seen": None, "updated_at": stamp,
                           "last_seen": stamp, "reason": "conflict"}
    return targets


_PHONE_REASONS = ("missing_phone", "invalid_phone", "phone_conflict")


def _phone_observations(db, events, targets):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    sources = (
        ("meta_phone_gaps", "P", "SELECT rowid,leadgen_id,first_seen,last_seen,'missing_phone' FROM meta_phone_gaps"),
        ("meta_phone_holds", "F", "SELECT rowid,leadgen_id,first_seen,last_seen,reason FROM meta_phone_holds"),
    )
    for table, prefix, query in sources:
        if table not in tables:
            continue
        for ref, mid, first, last, reason in db.execute(query):
            if (not mid or type(first) is not int or type(last) is not int or not 0 < first <= last
                    or reason not in _PHONE_REASONS or (prefix == "F" and reason == "missing_phone")):
                raise ValueError("Incomplete phone observation")
            key = "leadgen:" + mid
            previous = events.get(key)
            if previous:
                # Reservations and archived evidence outrank a form observation.
                if first < _age(previous):
                    previous["first_seen"] = first
                first = min(first, _age(previous))
                if previous["reason"] not in _PHONE_REASONS or previous["last_seen"] > last:
                    continue
            if key not in targets:
                events[key] = {"receipt": f"{prefix}-{ref}", "first_seen": first,
                               "last_seen": last, "reason": reason}


def _observations(db, events, targets):
    """Claims are acquired before fetching a form. They do not prove a write or a failure."""
    _phone_observations(db, events, targets)
    for ref, mid, claimed in db.execute("SELECT rowid,leadgen_id,claimed_at FROM leadgen_claims"):
        if not mid:
            raise ValueError("Missing Meta claim identity")
        key = "leadgen:" + mid
        if key in targets:
            continue
        # The worker stores datetime.now().isoformat() on the same host and can
        # renew a claim. Its timestamp cannot establish the form submission date.
        stamp = int(datetime.fromisoformat(claimed).timestamp())
        if stamp <= 0:
            raise ValueError("Invalid Meta claim time")
        if key not in events:
            events[key] = {"receipt": f"C-{ref}", "first_seen": None, "updated_at": stamp,
                           "last_seen": stamp, "reason": "claimed"}
        else:
            events[key]["claim_at"] = stamp


def _local():
    """Do not use the delivery writer: opening it can create or migrate tables."""
    from src.services.core.instagram import leadgen_delivery, leadgen_history

    events = {}
    with leadgen_history.open_ledger(leadgen_delivery._DB_PATH, read_only=True) as db:
        db.execute("BEGIN")
        for ref, mid, lid, updated in db.execute(
            """SELECT rowid,leadgen_id,lead_id,CAST(strftime('%s',updated_at) AS INTEGER)
               FROM meta_crm_receipts"""
        ):
            if not mid or not updated or updated < 0:
                raise ValueError("Incomplete local receipt")
            events["leadgen:" + mid] = {
                "receipt": f"M-{ref}", "first_seen": None, "updated_at": updated,
                "last_seen": updated, "reason": "pending", "target": lid,
            }
        targets = _confirmed(db, events)
        _observations(db, events, targets)
        return events, targets


def _unresolved(history, local, confirmed):
    pending = {}
    for key in history.keys() | local.keys():
        remote = history.get(key, {})
        receipt = local.get(key, {})
        event = dict(remote or receipt)
        if remote and receipt.get("first_seen") is not None:
            event["first_seen"] = min(remote["first_seen"], receipt["first_seen"])
        targets = set(confirmed.get(key, ()))
        if remote.get("low"):
            targets.update((remote["low"], remote["high"]))
        if receipt.get("reason") == "archive_review":
            event["reason"] = "archive_review"
        elif targets:
            if receipt.get("target"):
                targets.add(receipt["target"])
            if len(targets) == 1:
                continue
            event["reason"] = "conflict"
        if not targets and receipt and receipt["reason"] in ("pending", *_PHONE_REASONS):
            # A newer retry claim cannot replace the outcome of an actual check.
            if not remote or receipt["last_seen"] > remote["last_seen"] or (
                receipt["last_seen"] == remote["last_seen"] and receipt["reason"] != "missing_phone"
            ):
                event["reason"] = receipt["reason"]
                if event["reason"] in _PHONE_REASONS:
                    event["observed_at"] = receipt["last_seen"]
        event["last_seen"] = max(event["last_seen"], receipt.get("last_seen", 0), receipt.get("claim_at", 0))
        pending[key] = event
    return pending


async def collect(store):
    """Keep surviving evidence available during a single-source outage."""
    from src.database_pool import db_pool

    # Both production storage modes consume the same local recovery journal.
    # A separately supplied, self-contained store owns only its own history.
    pool = getattr(store, "pool", None)
    if not isinstance(pool, SQLiteMirror) and pool is not db_pool:
        return _unresolved(await _history(store), {}, {}), None
    missing = None
    try:
        local, confirmed = await asyncio.to_thread(_local)
    except Exception as exc:
        logger.warning("Local Meta review unavailable: %s", type(exc).__name__)
        local, confirmed, missing = {}, {}, "local"
    try:
        history = await _history(store)
    except Exception as exc:
        if missing:
            raise
        logger.warning("Hunter Meta review unavailable: %s", type(exc).__name__)
        history, missing = {}, "hunter"
    return _unresolved(history, local, confirmed), missing


def _age(row):
    return row["first_seen"] if row["first_seen"] is not None else row["updated_at"]


def summary(events, missing):
    cutoff = int(time.time()) - 86400
    result = {"recent": {}, "older": {}}
    for row in events.values():
        group = result["recent" if row["last_seen"] >= cutoff else "older"]
        group[row["reason"]] = group.get(row["reason"], 0) + 1
    result["oldest_at"] = min(map(_age, events.values()), default=None)
    if missing:
        result["missing"] = missing
    return result


async def _counts(store, refs, events):
    try:
        before = await phone_guard.checkpoint(store)
        if not refs:
            return {}, before is not None
        counts = await meta_events.deal_counts(store, refs)
        stable = before is not None and before == await phone_guard.checkpoint(store)
        if stable:
            for key, idx in refs.items():
                if before["cursor_leads"] <= events[key]["last_seen"]:
                    stable = False
                    if not counts[idx]:
                        counts[idx] = None
        return counts, stable
    except Exception as exc:
        logger.warning("Meta comparison unavailable: %s", type(exc).__name__)
        return {}, False


async def _note_warnings(store, refs):
    from . import delivery_notes
    from .storage import SQLiteMirror

    if not refs or not isinstance(getattr(store, "pool", None), SQLiteMirror):
        return {}
    try:
        return await delivery_notes.reference_counts(store, refs)
    except Exception as exc:
        logger.warning("Meta note comparison unavailable: %s", type(exc).__name__)
        return {}


async def compare(store):
    events, missing = await collect(store)

    def order(key):
        row = events[key]
        ref = row["receipt"]
        return _age(row), isinstance(ref, str), ref

    refs = {key: i for i, key in enumerate(sorted(events, key=order)[:50])}
    counts, fresh = await _counts(store, refs, events)
    markers = await _note_warnings(store, refs)
    items = []
    for key, idx in refs.items():
        row = events[key]
        item = {k: row[k] for k in ("receipt", "first_seen", "reason")}
        if row["first_seen"] is None:
            item["updated_at"] = row["updated_at"]
        if row["reason"] in _PHONE_REASONS:
            item["observed_at"] = row["observed_at"]
        item["deals"] = counts.get(idx)
        if item["reason"] == "pending" and item["deals"]:
            item["reason"] = "event_seen"
        if markers.get(idx):
            item["note_deals"] = markers[idx]
            if item["reason"] in ("pending", "event_seen") and not item["deals"]:
                item["reason"] = "note_seen"
        items.append(item)
    return {"items": items, "more": len(events) > 50, "fresh": fresh, "missing": missing}
