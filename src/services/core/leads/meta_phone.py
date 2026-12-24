"""Use the Oisha mirror to rule out unsafe Meta writes, never to select a customer."""
from __future__ import annotations

import os
import time
from asyncio import sleep as _pause

from ..crm.parallel import delivery_notes, duplicates, meta_events, phone_guard, runtime
from ..crm.parallel.storage import SQLiteMirror

_FAILED = "phone_check_failed"
_AMBIGUOUS = "ambiguous_phone"


class _EventSeen(Exception):
    """Hold the event without selecting the customer or assuming delivery."""


class _Changing(Exception):
    """A local read can be retried before any publishing code runs."""


async def _checkpoint(store, allow_retry):
    state = await phone_guard.checkpoint(store)
    if state is not None:
        return state
    if allow_retry and await store.sql(
        """SELECT 1 FROM parallel_crm_lease
           WHERE id=1 AND typeof(expires)='integer' AND expires>=?""",
        [int(time.time())],
    ):
        raise _Changing
    raise duplicates.IncompleteSnapshot


async def _read(store, key, allow_retry, external_id):
    before = await _checkpoint(store, allow_retry)
    seen = external_id and (await meta_events.deal_counts(store, {external_id: 0}))[0]
    contacts, deals = await duplicates.phone_index(store, None) if key and not seen else ({}, {})
    # Repeat submissions can leave the original event in the custom field.
    # A separate exact marker on any live deal also precludes a new write.
    if external_id and not seen:
        seen = (await delivery_notes.reference_counts(store, {external_id: 0}))[0]
    if before != await _checkpoint(store, allow_retry):
        raise _Changing
    if seen:
        raise _EventSeen
    return contacts.get(key, set()), deals.get(key, set())


async def _matches(store, key, local, external_id=None):
    event = external_id if local else None
    try:
        return await _read(store, key, local, event)
    except _Changing:
        if not local:
            raise
        # One short wait only. The webhook router serializes deliveries.
        await _pause(0.25)
        return await _read(store, key, False, event)


def _contradiction(contacts, deals, contact_id, active):
    if active is None:
        return bool(deals or (contacts and contacts != {contact_id}))
    if deals and deals != {active["id"]}:
        return True
    if contacts:
        links = active["_embedded"]["contacts"]
        return len(links) != 1 or type(links[0]["id"]) is not int or links[0]["id"] not in contacts
    return False


async def check(phone, *, external_id=None, recovery=False, contact_id=None, active=None):
    """A single visible alias can still contradict a precise remote lookup."""
    if not runtime.enabled():
        return None
    # A shared-only deployment is already quota-blocked. Keep the original
    # strict remote checks there. A configured local mirror must never be skipped.
    if recovery and not os.getenv("OISHA_CRM_SQLITE_PATH") and runtime.storage_status() != "local_mirror":
        return None
    try:
        key = duplicates.overlap_key(phone) if phone else None
        if not key and (phone or not external_id):
            return _FAILED
        store = await runtime.get_store()
        local = isinstance(store.pool, SQLiteMirror)
        if recovery and not local:
            return _FAILED
        contacts, deals = await _matches(store, key, local, external_id)
        if len(contacts) > 1 or len(deals) > 1:
            return _AMBIGUOUS
        if recovery and _contradiction(contacts, deals, contact_id, active):
            return _AMBIGUOUS
    except _EventSeen:
        return "event_seen"
    except Exception:
        return _FAILED
    return None
