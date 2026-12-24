"""Reconcile unfinished Direct acceptances and deferred DM notifications."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time

from ..chat_manager import store
from ..crm.amocrm_pipeline_config import SALES_NEW_STATUS_ID
from ..crm.non_client_filter import is_lead_marked_as_non_client
from ..leads.hunter_claims import Claim
from . import direct_events, direct_sources
from .leadgen_phone import canonical

log = logging.getLogger(__name__)
_SCHEMA = """CREATE TABLE IF NOT EXISTS ig_direct_acceptance (
    holder TEXT PRIMARY KEY, uid TEXT NOT NULL, lead INTEGER NOT NULL, contact INTEGER NOT NULL,
    sender TEXT NOT NULL, created INTEGER NOT NULL, identities TEXT NOT NULL, started INTEGER NOT NULL)"""
_NOTICE = """CREATE TABLE IF NOT EXISTS ig_direct_notice (
    sender TEXT PRIMARY KEY, fields TEXT NOT NULL, received INTEGER NOT NULL)"""


async def remember(writer, item, claim):
    await writer._sql(
        "INSERT INTO ig_direct_acceptance VALUES (?,?,?,?,?,?,?,?)",
        [claim.post, item.uid, item.lead, item.contact, item.sender, item.created,
         claim.payload, int(time.time())],
    )


async def forget(writer, holder):
    await writer._sql("DELETE FROM ig_direct_acceptance WHERE holder=?", [holder])


async def recover(service, chats):
    writer = service.writer
    await writer._sql(_SCHEMA)
    for row in await writer._sql("SELECT * FROM ig_direct_acceptance"):
        try:
            await _recover_one(service, row, chats)
        except Exception as exc:  # noqa: BLE001 - retain checkpoint through service outages
            log.warning("IG Direct confirmation pending lead=%s error=%s", row["lead"], type(exc).__name__)


async def _recover_one(service, row, chats):
    from .direct_intake import _matches, _safe

    writer = service.writer
    keys = json.loads(row["identities"])
    holder = row["holder"]
    claim = Claim(writer._sql, keys, "")
    claim.post = holder
    held = await writer._sql("SELECT key FROM hunter_keys WHERE claim_owner=?", [holder])
    if not held:
        # A crash just before arm or just after release. Never touch another lease.
        if time.time() - row["started"] > 300:
            await forget(writer, holder)
        return
    if not claim.complete(held):
        return
    lid, cid = row["lead"], row["contact"]
    item = direct_sources.Chat(row["uid"], lid, cid, row["created"], "", row["sender"], "", "")
    phone, = [key.removeprefix("phone:") for key in keys if key.startswith("phone:")]
    if not _safe(item, phone):
        return
    current = [chat for chat in chats if chat.uid == item.uid]
    if current:
        # The POST never completed. Release only after the original request has timed out.
        if (len(current) == 1 and current[0].lead == lid and current[0].contact == cid
                and time.time() - row["started"] > 300 and await service._current(current[0])):
            await claim.release()
            await forget(writer, holder)
        return
    lead = await service._lead(lid)
    if not _matches(lead, lid, cid) or lead["status_id"] != SALES_NEW_STATUS_ID:
        return
    if phone not in {canonical(v["value"]) for v in await service._contact(cid)}:
        return
    await claim.bind(lid)
    if item.sender and item.created:
        await service._attach_card(item.sender, phone, lid, item.created)
    await claim.release()
    await forget(writer, holder)
    log.info("IG Direct confirmed after recovery lead=%s", lid)


def save_notice(sender, lead, confirmed):
    """Keep only the existing lead fields, without the message text or history."""
    if not direct_events.enabled() or not re.fullmatch(r"[1-9][0-9]{0,24}", sender):
        return
    try:
        with store._conn() as db:
            db.execute(_NOTICE)
            if confirmed or not lead.serious:
                db.execute("DELETE FROM ig_direct_notice WHERE sender=?", (sender,))
            elif lead.data.get("phone") in lead.callbacks:
                db.execute("INSERT OR REPLACE INTO ig_direct_notice VALUES (?,?,?)",
                           (sender, json.dumps(lead.data), int(time.time())))
    except (OSError, sqlite3.Error) as exc:
        log.warning("IG Direct notice unavailable: %s", type(exc).__name__)


def _notices():
    with store._conn() as db:
        db.execute(_NOTICE)
        db.execute("DELETE FROM ig_direct_notice WHERE received<?", (int(time.time()) - 7 * 86400,))
        return [tuple(r) for r in db.execute("SELECT sender,fields,received FROM ig_direct_notice")]


def _take(row):
    with store._conn() as db:
        return db.execute("DELETE FROM ig_direct_notice WHERE sender=? AND fields=? AND received=?", row).rowcount == 1


async def replay(service, holds):
    for row in await asyncio.to_thread(_notices):
        try:
            await _replay_one(service, row, holds)
        except Exception as exc:  # noqa: BLE001 - keep other notices independent
            log.warning("IG Direct notice deferred: %s", type(exc).__name__)


async def _replay_one(service, row, holds):
    from . import dm_manager
    from .direct_intake import _matches, _safe

    sender, fields, _ = row
    data = json.loads(fields)
    number = data["phone"]
    lookup = service.writer._known_lead
    lid = await lookup(["direct:ig:" + sender])
    if not lid or lid in holds or await lookup(["phone:" + number]) != lid:
        return
    lead = await service._lead(lid)
    cid = direct_sources.one_id(lead, "contacts")
    if not cid or not _matches(lead, lid, cid) or await lookup([f"direct:contact:{cid}"]) != lid:
        return
    if not _safe(direct_sources.Chat("", lid, cid, 0, "", sender, "", ""), number):
        return
    if (await is_lead_marked_as_non_client(service.crm.amo, lid, lead))[0]:
        return
    if number not in {canonical(v["value"]) for v in await service._contact(cid)}:
        return
    if await asyncio.to_thread(_take, row):
        dm = dm_manager.DMLead(data=data, callbacks=(number,))
        dm_manager._synced[sender] = tuple(data.get(f, "") for f in dm_manager.FIELDS) + (dm.callbacks, True)
        await asyncio.to_thread(dm_manager.notify_lead, sender, dm, [], "", lid)
