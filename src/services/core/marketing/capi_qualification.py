"""Only dated entries into the approved sales stage can qualify a Meta lead."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime

from src.services.call_analytics.talk_stage import moved_on_pickup

from ..instagram import leadgen_delivery, leadgen_history
from . import attribution_store, capi_ledger, meta_capi, meta_capi_store

SALES = 11162698
TALK = 87609522
_INTERVAL = 120
_OVERLAP = 600


def _stage(items):
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        return None
    stage = items[0].get("lead_status")
    if not isinstance(stage, dict) or type(stage.get("id")) is not int:
        return None
    if type(stage.get("pipeline_id")) is not int or stage["pipeline_id"] < 1:
        return None
    return stage["pipeline_id"], stage["id"]


def _talk(event, start, end):
    at, lid = event.get("created_at"), event.get("entity_id")
    before = _stage(event.get("value_before"))
    return (
        event.get("type") == "lead_status_changed" and event.get("entity_type") == "lead"
        and type(at) is int and start <= at <= end and type(lid) is int and lid > 0
        and before is not None and before[1] > 0 and before != (SALES, TALK)
        and _stage(event.get("value_after")) == (SALES, TALK)
    )


async def _transitions(start, end):
    from src.services.command_center.daily_closing import _amo_request_page

    from ..instagram.leadgen_router import _amocrm_instance

    amo = _amocrm_instance()
    params = {"limit": 100, "filter[type]": "lead_status_changed", "filter[entity]": "lead",
              "filter[created_at][from]": start, "filter[created_at][to]": end}
    found = []
    for page in range(1, 21):
        response = await _amo_request_page(amo, amo.base_url + "/api/v4/events", dict(params, page=page))
        if response.status_code == 204 and page == 1:
            return []
        if response.status_code != 200:
            raise ValueError("Incomplete CRM event history")
        data = response.json()
        events = data["_embedded"]["events"]
        if not isinstance(events, list) or not events:
            raise ValueError("Invalid CRM event page")
        found.extend((e["created_at"], e["entity_id"]) for e in events if _talk(e, start, end))
        if not data["_links"].get("next"):
            return sorted(set(found))
    raise ValueError("CRM event history not fully paged")


def _match(lid, at):
    """Select the latest verified form submitted before this transition, including archived rows."""
    path = attribution_store._DB_PATH.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True, timeout=5)) as attrs:
        rows = attrs.execute(
            "SELECT leadgen_id,created_at FROM lead_attribution WHERE lead_id=?", (lid,),
        ).fetchall()
    if not rows:
        return None
    candidates = []
    for mid, created in rows:
        try:
            stamp = datetime.fromisoformat(created)
        except (TypeError, ValueError):
            continue
        if (isinstance(mid, str) and mid.isascii() and mid.isdigit()
                and stamp.tzinfo is not None and stamp.timestamp() <= at):
            candidates.append((stamp.timestamp(), mid))
    candidates.sort(reverse=True)
    if not candidates or (len(candidates) > 1 and candidates[0][0] == candidates[1][0]):
        return None
    mid = candidates[0][1]
    with leadgen_history.open_ledger(leadgen_delivery._DB_PATH, read_only=True) as db:
        tables = ["deliveries"]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='deliveries_archive'").fetchone():
            tables.append("deliveries_archive")
        queries = {"deliveries": "SELECT 1 FROM deliveries WHERE leadgen_id=? AND lead_id=? AND amocrm_ok=1",
                   "deliveries_archive": "SELECT 1 FROM deliveries_archive WHERE leadgen_id=? AND lead_id=? AND amocrm_ok=1"}
        return mid if any(db.execute(queries[table], (mid, lid)).fetchone() for table in tables) else None


async def _qualify(dataset, lid, at):
    sql = capi_ledger.pool.execute
    await sql("CREATE TABLE IF NOT EXISTS capi_talk_matches (dataset TEXT, lead INTEGER, at INTEGER,"
              " mid TEXT NOT NULL, PRIMARY KEY(dataset,lead,at))")
    key = [dataset, lid, at]
    match_sql = "SELECT mid FROM capi_talk_matches WHERE dataset=? AND lead=? AND at=?"
    bound = await sql(match_sql, key)
    if not bound:
        mid = await asyncio.to_thread(_match, lid, at)
        if not mid:
            return
        await sql("INSERT INTO capi_talk_matches VALUES (?,?,?,?) ON CONFLICT DO NOTHING", [*key, mid])
        bound = await sql(match_sql, key)
    mid = bound[0]["mid"]
    if await meta_capi_store.get_event_status(mid, "QualifiedLead") is None:
        await meta_capi.send_crm_event(
            mid, "QualifiedLead", amo_lead_id=lid, source="amocrm_status", event_time=at,
        )


async def scan():
    raw = os.getenv("OISHA_CAPI_TALK_SINCE", "")
    if not raw.isdigit() or not int(raw) or not meta_capi.is_enabled():
        return
    cfg = meta_capi._config()
    if cfg.get("test_code"):
        return
    now = int(time.time())
    since = max(int(raw), now - 7 * 86400)
    sql = capi_ledger.pool.execute
    await sql("CREATE TABLE IF NOT EXISTS capi_talk_cursor (dataset TEXT PRIMARY KEY, through INTEGER)")
    rows = await sql("SELECT through FROM capi_talk_cursor WHERE dataset=?", [cfg["dataset_id"]])
    last = rows[0]["through"] if rows else None
    if since >= now or (last is not None and now - last < _INTERVAL):
        return
    start = max(since, last - _OVERLAP) if last is not None else since
    end = min(now, start + 6 * 3600)
    for at, lid in await _transitions(start, end):
        if await moved_on_pickup(lid, at):
            continue  # Oisha moved it because the phone was answered, not because they talked
        await _qualify(cfg["dataset_id"], lid, at)
    await sql(
        "INSERT INTO capi_talk_cursor VALUES (?,?) ON CONFLICT(dataset) DO UPDATE "
        "SET through=MAX(through,excluded.through)", [cfg["dataset_id"], end],
    )
