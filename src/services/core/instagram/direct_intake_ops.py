"""Cohesive helpers and CRM operations for Instagram Direct intake."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from dataclasses import replace

from ..crm.amocrm_pipeline_config import SALES_NEW_STATUS_ID, SALES_PIPELINE_ID
from . import direct_recovery
from . import direct_sources as source
from .leadgen_phone import canonical
from .leadgen_quota import _pages

log = logging.getLogger(__name__)
_UNSORTED = "/api/v4/leads/unsorted"
_BATCH = 100


async def decline_private_chats(crm, *, is_private_chat_fn):
    """amoCRM receives Instagram natively, so owner-private chats are declined after arrival."""
    found = []
    async for row in _pages(crm, _UNSORTED, {"filter[category][]": "chats"}):
        meta = row.get("metadata") or {}
        if row.get("category") != "chats" or not str(meta.get("service") or "").startswith("instagram"):
            continue
        if is_private_chat_fn((meta.get("origin") or {}).get("chat_id"), (meta.get("client") or {}).get("name")):
            found.append(row["uid"])
    for uid in found:
        await crm.decline(uid)
    if found:
        log.info("IG Direct private chats declined=%s", len(found))


async def _rows(crm, uid=None):
    params = {"filter[category][]": "chats", "filter[pipeline_id]": SALES_PIPELINE_ID}
    if uid:
        params["filter[uid]"] = uid
    async for row in _pages(crm, _UNSORTED, params):
        item = source.parse(row)
        if item:
            yield item


def _values(contact):
    return [value for field in contact["custom_fields_values"] or [] if field.get("field_code") == "PHONE"
            for value in field["values"]]


def _matches(lead, lid, cid):
    return (lead.get("id") == lid and lead.get("pipeline_id") == SALES_PIPELINE_ID
            and not lead.get("is_deleted") and type(lead.get("status_id")) is int
            and lead["status_id"] > 0 and lead["status_id"] not in (142, 143)
            and source.one_id(lead, "contacts") == cid)


def _identities(item):
    return [*item.keys, f"lead:{item.lead}", f"cid:{item.contact}"] + (
        [f"user:{item.username}"] if item.username else [])


def _unique(chats):
    counts = Counter(key for item in chats for key in _identities(item))
    return [item for item in chats if all(counts[k] == 1 for k in _identities(item))]


async def saved_numbers(intake, chats, *, retry_after, safe_fn):
    """Unsorted chats whose own card already holds a phone, for example one typed in by a seller."""
    from ..crm.team_roster import find_staff

    now = time.monotonic()
    due = {item.contact: item for item in chats if retry_after.get(("saved", item.uid), 0) <= now}
    ids = sorted(due)
    found = {}
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        data = await intake.crm.get("/api/v4/contacts", {"filter[id][]": batch, "with": "leads", "limit": 250})
        if len(retry_after) >= 3000:
            retry_after.clear()
        retry_after.update({("saved", due[cid].uid): now + 600 for cid in batch})
        for contact in (data.get("_embedded") or {}).get("contacts") or []:
            item = due.get(contact.get("id"))
            # A contact with another deal is a returning client. A person decides about that chat.
            if not item or contact.get("is_deleted") or source.one_id(contact, "leads") != item.lead:
                continue
            phones = [canonical(v["value"]) for v in _values(contact)]
            if phones and all(n and safe_fn(item, n) and not find_staff(n) for n in phones):
                found[item.contact] = phones
    return found


async def save_extras(intake, item, extra, *, safe_fn, verify=None):
    """Append the other numbers of the same message. False means that the message must be retried."""
    from ..crm.team_roster import find_staff

    complete = True
    for number in dict.fromkeys(extra):
        if not safe_fn(item, number) or find_staff(number) or await intake._foreign(item, number):
            log.warning("IG Direct extra phone skipped lead=%s", item.lead)
        elif not await intake._save(item, number, verify=verify):
            complete = False
    return complete


async def accepted_chat_flow(intake, event, *, is_private_chat_fn, safe_fn):
    """An authenticated CRM message can resolve a previously accepted chat in place."""
    from ..crm.team_roster import find_staff
    from . import history_chats

    _, _, cid, chat = event.key.split(":", 3)
    cid = int(cid)
    if is_private_chat_fn(chat, "") or find_staff(event.number):
        return False

    async def route():
        rows = await history_chats._read(intake.crm, history_chats._TALKS, {"filter[contact_id]": cid})
        # A filter that returns another contact or ambiguous references must fail closed.
        if any(history_chats._reference(row, "contact_id", "contacts") != cid for row in rows):
            return None
        relevant = [row for row in rows if row.get("chat_id") == chat]
        talks = [history_chats._talk(row) for row in relevant]
        if not talks or any(t is None for t in talks):
            return None
        destinations = {(t.lead, t.contact) for t in talks}
        if len(destinations) != 1:
            return None
        item = talks[0]
        if item.created and item.created > event.received + 30:
            return None
        if not _matches(await intake._lead(item.lead), item.lead, cid):
            return None
        contact = await intake.crm.get(f"/api/v4/contacts/{cid}")
        if contact.get("id") != cid or contact.get("is_deleted"):
            return None
        username = history_chats.contact_handle(contact, strict=True)
        if is_private_chat_fn(chat, contact.get("name")) or not safe_fn(
                replace(item, username=username), event.number):
            return None
        return item.lead

    lid = await route()
    if not lid:
        return False
    item = source.Chat("", lid, cid, 0, chat, "", "", "")
    keys = [event.key, f"direct:contact:{cid}", f"phone:{event.number}"]
    if not safe_fn(item, event.number) or not (claim := await intake.writer._reserve(keys)):
        return False
    async with claim:
        if await intake.writer._known_lead(keys) not in (None, lid):
            return False

        async def current():
            return await route() == lid

        if not await intake._save(item, event.number, verify=current):
            return False
        if not await save_extras(intake, item, event.extra, safe_fn=safe_fn, verify=current):
            return False
        # No new deal, acceptance, merge, or permanent identity binding is needed.
        log.info("IG Direct existing contact phone confirmed")
        return True


async def profile_phone_probe(intake, item, *, retry_after, is_private_contact_fn):
    if not intake.graph.configured:
        return ""
    now = time.monotonic()
    key = (item.uid, item.sender, item.username)
    if intake.probes >= 15 or retry_after.get(key, 0) > now:
        return ""
    intake.probes += 1
    if len(retry_after) >= 3000:
        retry_after.clear()
    retry_after[key] = now + 600
    name = item.username
    if item.sender:
        verified = await source.sender_handle(intake.graph, item.sender)
        if not verified or (name and verified != name):
            return ""
        name = verified
    if not name:
        contact = await intake.crm.get(f"/api/v4/contacts/{item.contact}")
        if contact.get("id") != item.contact or contact.get("is_deleted"):
            return ""
        name = source.contact_handle(contact)
    if not name or is_private_contact_fn(username=name):
        retry_after[key] = now + 6 * 3600
        return ""
    number = await source.profile_phone(intake.graph, name)
    if not number:
        retry_after[key] = now + 6 * 3600
    return number


async def promote_chat(intake, target, item, number, claim, *, safe_fn, saved=()):
    if not await intake._current(target):
        return False
    if not await intake._save(item, number, target, saved=saved):
        return False
    if not await intake._current(target) or not safe_fn(item, number):
        return False
    await direct_recovery.remember(intake.writer, item, claim)
    await claim.arm()
    try:
        receipt = await intake.crm.accept(item.uid)
    except Exception:  # noqa: BLE001 - reconcile every uncertain POST
        # An interrupted POST may have succeeded. Reconcile the original lead only.
        if await intake._current(target):
            await direct_recovery.forget(intake.writer, claim.post)
            log.warning("IG Direct still unsorted lead=%s", item.lead)
            return False
    else:
        if (source.one_id(receipt, "leads") != item.lead
                or source.one_id(receipt, "contacts") != item.contact):
            raise ValueError("Unconfirmed acceptance")
    lead = await intake._lead(item.lead)
    if not _matches(lead, item.lead, item.contact) or lead["status_id"] != SALES_NEW_STATUS_ID:
        raise ValueError("Unconfirmed lead")
    await claim.bind(item.lead)
    return True


async def followup_chat_event(intake, event, lid, *, safe_fn):
    # Only previously confirmed Direct bindings may append a later customer-supplied phone.
    lead = await intake._lead(lid)
    cid = source.one_id(lead, "contacts")
    if not cid or not _matches(lead, lid, cid):
        return False
    parts = event.key.split(":")
    if parts[1] == "chat" and int(parts[2]) != cid:
        return False
    sender = parts[2] if parts[1] == "ig" else ""
    item = source.Chat("", lid, cid, 0, "", sender, "", "")
    keys = [event.key, f"phone:{event.number}", f"direct:contact:{cid}"]
    if await intake.writer._known_lead([keys[-1]]) != lid:
        return False
    if not safe_fn(item, event.number) or not (claim := await intake.writer._reserve(keys)):
        return False
    async with claim:
        if await intake.writer._known_lead(keys) != lid or not await intake._save(item, event.number):
            return False
        if not await save_extras(intake, item, event.extra, safe_fn=safe_fn):
            return False
        await claim.arm()
        await claim.bind(lid)
        return True


async def confirmed_direct_note(
    writer,
    sender,
    number,
    details,
    *,
    crm_cls,
    limiter,
    is_excluded_phone_fn,
    is_private_contact_fn,
    is_non_client_fn,
):
    """Do not open a competing deal while amoCRM is delivering its Instagram chat."""
    await writer.init()
    lid = await writer._known_lead([f"direct:ig:{sender}"])
    if not lid or await writer._known_lead([f"phone:{number}"]) != lid:
        return None
    crm = crm_cls(writer.amocrm, limiter=limiter)
    lead = await crm.get(f"/api/v4/leads/{lid}", {"with": "contacts"})
    cid = source.one_id(lead, "contacts")
    if not cid or not _matches(lead, lid, cid) or is_excluded_phone_fn(number):
        return None
    if await writer._known_lead([f"direct:contact:{cid}"]) != lid:
        return None
    if is_private_contact_fn(lead_id=lid, contact_id=cid, user_id=sender, phone=number):
        return None
    contact = await crm.get(f"/api/v4/contacts/{cid}")
    if contact.get("id") != cid or contact.get("is_deleted") or source.stopped(contact.get("name") or ""):
        return None
    if number not in {canonical(v["value"]) for v in _values(contact)}:
        return None
    if (await is_non_client_fn(writer.amocrm, lid, lead))[0]:
        return None
    if details and not await asyncio.to_thread(writer.amocrm.add_lead_note, lid, f"[Instagram Direct] {details}"):
        return None
    return lid
