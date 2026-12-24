"""Exclusive self-phone writes. Phone equality alone cannot move a CRM contact."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import time

from ...leads import hunter_claims as claims
from ...leads.hunter import HunterWriter, normalize_username
from ..amocrm import phone_lookup
from ..parallel.duplicates import digits
from ..tg_amo_bridge.analyzer import CLOSED_STATUS_IDS


class UnsafeLink(Exception):
    """The target, contact or sender could not be verified."""


def _id(value):
    if type(value) is not int or value <= 0:
        raise UnsafeLink
    return value


def _open(lead, expected):
    if not isinstance(lead, dict) or _id(lead.get("id")) != expected or lead.get("is_deleted"):
        raise UnsafeLink
    return _id(lead.get("status_id")) not in CLOSED_STATUS_IDS


def primary(lead, lead_id):
    if not _open(lead, lead_id):
        raise UnsafeLink
    contacts = (lead.get("_embedded") or {}).get("contacts", lead.get("contacts"))
    if not isinstance(contacts, list):
        raise UnsafeLink
    if not contacts:
        return None
    ids = {_id(c["id"]) for c in contacts}
    if len(ids) == 1:
        return ids.pop()
    mains = [c["id"] for c in contacts if c.get("is_main") is True]
    if len(mains) != 1:
        raise UnsafeLink
    return mains[0]


async def _require_closed(crm, ids, target):
    for other in ids - {target}:
        if _open(await crm.get_lead(_id(other)), other):
            raise UnsafeLink


def _keys(phone, sender_id, username):
    keys = [f"phone:{phone}"]
    if sender_id:
        keys.append(f"ext:tg:{_id(sender_id)}")
    user = normalize_username(username)
    if user:
        keys.append(f"user:{user}")
    return keys


async def _bindings(writer, keys, sender_id, bridge):
    found = [await writer._known_lead([key]) for key in keys]
    if bridge is not None and sender_id and hasattr(bridge, "get_chat_link"):
        cached = await bridge.get_chat_link(sender_id)
        if cached and cached.get("linked_lead_id") is not None:
            found.append(_id(cached["linked_lead_id"]))
    return found


@asynccontextmanager
async def reserve(crm, pool, bridge, lead_id, phone, sender_id, username):
    keys = _keys(phone, sender_id, username)
    if pool is None:
        if len(keys) != 1 or bridge is not None:
            raise UnsafeLink
        yield None
        return
    writer = HunterWriter(crm, pool)
    await writer._sql(claims.KEY_SCHEMA)
    await claims.ensure_schema(writer._sql)
    claim = await writer._reserve(keys)
    if not claim:
        raise claims.LeaseLost
    async with claim:
        ids = await _bindings(writer, keys, sender_id, bridge)
        await _require_closed(crm, set(ids) - {None}, lead_id)
        yield PhoneClaim(claim, keys[0], ids[0])


class PhoneClaim:
    def __init__(self, claim, phone_key, previous):
        self.claim = claim
        self.key = phone_key
        self.previous = previous

    async def arm(self):
        await self.claim.arm()

    async def record(self, lead_id):
        # Sender and username were locked for verification only.
        rows = await self.claim.sql(
            """UPDATE hunter_keys SET lead_id=?, updated_at=?
               WHERE key=? AND claim_owner=? AND lead_id IS ? RETURNING key""",
            [lead_id, int(time.time()), self.key, self.claim.post, self.previous],
        )
        if len(rows) != 1 or rows[0]["key"] != self.key:
            raise claims.UnconfirmedWrite


async def _match(crm, phone):
    if hasattr(crm, "get_contact_by_phone"):
        with phone_lookup.checked_writes():
            row = await asyncio.to_thread(crm.get_contact_by_phone, phone)
        return row
    rows = await crm.find_contacts_by_phone_async(phone)
    if not isinstance(rows, list) or len(rows) > 1:
        raise UnsafeLink
    return rows[0] if rows else None


def _numbers(contact, cid):
    if _id(contact["id"]) != cid or contact.get("is_deleted"):
        raise UnsafeLink
    values = contact["custom_fields_values"]
    if values is not None and not isinstance(values, list):
        raise UnsafeLink
    numbers = set()
    for field in values or []:
        if str(field.get("field_code")).upper() == "PHONE":
            for item in field["values"]:
                number = digits(item["value"])
                if not number:
                    raise UnsafeLink
                numbers.add(number)
    return numbers


async def _details(crm, cid):
    getattr(crm, "_contact_details_cache", {}).pop(cid, None)
    return await crm.get_contact_details_async(cid)


async def _check_links(crm, contact, lead_id):
    linked = (contact.get("_embedded") or {}).get("leads")
    if linked is None:
        return
    if not isinstance(linked, list):
        raise UnsafeLink
    ids = {_id(item["id"]) for item in linked}
    if lead_id not in ids:
        raise UnsafeLink
    await _require_closed(crm, ids, lead_id)


async def contact_status(crm, lead_id, cid, phone):
    number = digits(phone)
    if not number:
        raise UnsafeLink
    match = await _match(crm, phone)
    if match is not None:
        if not cid or number not in _numbers(match, cid):
            raise UnsafeLink
        await _check_links(crm, match, lead_id)
    if not cid:
        return False
    contact = await _details(crm, cid)
    numbers = _numbers(contact, cid)
    await _check_links(crm, contact, lead_id)
    if (number in numbers) != (match is not None):
        raise UnsafeLink
    # The downstream legacy patch helper treats a matching suffix as success.
    if any(n != number and n[-9:] == number[-9:] for n in numbers):
        raise UnsafeLink
    return number in numbers


async def attach(crm, lead_id, cid, name, phone):
    if cid:
        if not await crm.add_phone_to_contact_async(cid, phone):
            raise claims.UnconfirmedWrite
        action = "added_to_contact"
    else:
        kwargs = {"strict_receipt": True} if hasattr(crm, "_load_token") else {}
        cid = await asyncio.to_thread(crm.create_contact, name, phone, **kwargs)
        if type(cid) is not int or cid <= 0 or not await crm.link_contact_to_lead_async(lead_id, cid):
            raise claims.UnconfirmedWrite
        action = "created_and_linked"
    details = await _details(crm, cid)
    if digits(phone) not in _numbers(details, cid):
        raise claims.UnconfirmedWrite
    await _check_links(crm, details, lead_id)
    return cid, action
