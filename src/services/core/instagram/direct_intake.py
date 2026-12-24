"""Promote one Instagram chat in place. Never POST a standalone contact or deal."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter
from dataclasses import replace

import requests

from ..amocrm_mcp.client import RateLimiter, ReadOnlyAmoClient
from ..crm.amocrm.phone_lookup import exact_contact
from ..crm.amocrm_pipeline_config import SALES_NEW_STATUS_ID, SALES_PIPELINE_ID
from ..crm.non_client_filter import is_lead_marked_as_non_client
from ..crm.phone_blacklist import is_excluded_phone
from ..crm.privacy_exclusions import is_private_chat, is_private_contact
from ..leads.hunter import HunterWriter
from . import direct_events as events
from . import direct_recovery
from . import direct_sources as source
from .leadgen_phone import canonical
from .leadgen_quota import _pages

log = logging.getLogger(__name__)
_UNSORTED = "/api/v4/leads/unsorted"
_LIMIT = RateLimiter(0.55)
_lock = asyncio.Lock()
_retry_after = {}
_next_subscription_check = 0
sees_replies = False  # amoCRM chiquvchi xabarlarni ham yuborishi tasdiqlangan (crm_reply shunga suyanadi)


class DirectCRM(ReadOnlyAmoClient):
    """Private, fixed-purpose operation. Leave the public MCP allowlists unchanged."""

    async def accept(self, uid):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid):
            raise ValueError("Invalid unsorted UID")
        return await self._send(requests.post, f"{_UNSORTED}/{uid}/accept",
                                json={"status_id": SALES_NEW_STATUS_ID}, idempotent=False)

    async def decline(self, uid):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid):
            raise ValueError("Invalid unsorted UID")
        return await self._send(requests.delete, f"{_UNSORTED}/{uid}/decline", json={}, idempotent=False)


async def decline_private(crm):
    """amoCRM receives Instagram natively, so owner-private chats are declined after arrival."""
    found = []
    async for row in _pages(crm, _UNSORTED, {"filter[category][]": "chats"}):
        meta = row.get("metadata") or {}
        if row.get("category") != "chats" or not str(meta.get("service") or "").startswith("instagram"):
            continue
        if is_private_chat((meta.get("origin") or {}).get("chat_id"), (meta.get("client") or {}).get("name")):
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


def _safe(item, number=""):
    return not (is_private_contact(lead_id=item.lead, contact_id=item.contact, phone=number,
                                   username=item.username, user_id=item.sender)
                or (number and is_excluded_phone(number)))


def _values(contact):
    return [value for field in contact["custom_fields_values"] or [] if field.get("field_code") == "PHONE"
            for value in field["values"]]


def _matches(lead, lid, cid):
    return (lead.get("id") == lid and lead.get("pipeline_id") == SALES_PIPELINE_ID
            and not lead.get("is_deleted") and type(lead.get("status_id")) is int
            and lead["status_id"] > 0 and lead["status_id"] not in (142, 143)
            and source.one_id(lead, "contacts") == cid)


def _unique(chats):
    counts = Counter(key for item in chats for key in _identities(item))
    return [item for item in chats if all(counts[k] == 1 for k in _identities(item))]


def _identities(item):
    return [*item.keys, f"lead:{item.lead}", f"cid:{item.contact}"] + (
        [f"user:{item.username}"] if item.username else [])


class DirectIntake:
    def __init__(self, crm, writer, graph):
        self.crm, self.writer, self.graph = crm, writer, graph
        self.probes = 0
        self.lookups = 0
        self.talk_lookups = 0

    async def run(self):
        async with _lock:
            await self.writer.init()
            pending = await asyncio.to_thread(events.pending)
            chats = [item async for item in _rows(self.crm)]
            await direct_recovery.recover(self, chats)
            rows = await self.writer._sql(
                "SELECT key, lead_id FROM hunter_keys WHERE key IN (SELECT value FROM json_each(?))",
                [json.dumps([e.key for e in pending])],
            ) if pending else []
            bindings = {row["key"]: row["lead_id"] for row in rows}
            evidence = {}
            for event in pending:
                evidence.setdefault(bindings.get(event.key), set()).add(event.number)
            holds = {lid for lid, phones in evidence.items() if "" in phones or len(phones) > 1}
            holds.discard(None)
            active = {key for item in chats for key in item.keys}
            by_contact = {}
            for event in pending:
                if event.key.startswith("direct:chat:"):
                    cid = event.key.split(":", 3)[2]
                    by_contact.setdefault(cid, set()).add(event.number)
            by_name = {}
            for event in pending:
                if event.key in active or bindings.get(event.key) in holds:
                    continue
                try:
                    if event.key.startswith("direct:chat:") and not bindings.get(event.key):
                        cid = event.key.split(":", 3)[2]
                        if (len(by_contact[cid]) != 1 or not event.number
                                or f"direct:contact:{cid}" in active):
                            continue
                    await self._route(event, chats, by_name, bindings.get(event.key))
                except Exception as exc:  # noqa: BLE001 - isolate provider failures
                    log.warning("IG Direct callback deferred: %s", type(exc).__name__)
            for item in _unique(chats):
                try:
                    await self._process(item, pending, by_name)
                except Exception as exc:  # noqa: BLE001 - isolate provider failures
                    log.warning("IG Direct intake deferred lead=%s error=%s", item.lead, type(exc).__name__)
            await direct_recovery.replay(self, holds)
            log.info("IG Direct checked=%s pending=%s", len(chats), len(pending))

    async def _route(self, event, chats, by_name, lid):
        if lid:
            if event.number and await self._followup(event, lid):
                await asyncio.to_thread(events.done, event)
        elif event.key.startswith("direct:chat:") and event.number:
            if self.talk_lookups < 10 and _retry_after.get(event, 0) < time.monotonic():
                self.talk_lookups += 1
                if await self._accepted_chat(event):
                    await asyncio.to_thread(events.done, event)
                else:
                    if len(_retry_after) >= 3000:
                        _retry_after.clear()
                    _retry_after[event] = time.monotonic() + 300
        elif event.key.startswith("direct:ig:") and any(c.username and not c.sender for c in chats):
            sender = event.key.split(":")[-1]
            if (self.lookups < 10 and not is_private_contact(user_id=sender)
                    and _retry_after.get(event, 0) < time.monotonic()):
                self.lookups += 1
                username = await source.sender_handle(self.graph, sender)
                if username:
                    by_name.setdefault(username, []).append(sender)
                if not any(c.username == username and username for c in chats):
                    _retry_after[event] = time.monotonic() + 600

    async def _accepted_chat(self, event):
        """An authenticated CRM message can resolve a previously accepted chat in place."""
        from ..crm.team_roster import find_staff
        from . import history_chats

        _, _, cid, chat = event.key.split(":", 3)
        cid = int(cid)
        if is_private_chat(chat, "") or find_staff(event.number):
            return False

        async def route():
            rows = await history_chats._read(self.crm, history_chats._TALKS, {"filter[contact_id]": cid})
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
            if not _matches(await self._lead(item.lead), item.lead, cid):
                return None
            contact = await self.crm.get(f"/api/v4/contacts/{cid}")
            if contact.get("id") != cid or contact.get("is_deleted"):
                return None
            username = history_chats.contact_handle(contact, strict=True)
            if is_private_chat(chat, contact.get("name")) or not _safe(
                    replace(item, username=username), event.number):
                return None
            return item.lead

        lid = await route()
        if not lid:
            return False
        item = source.Chat("", lid, cid, 0, chat, "", "", "")
        keys = [event.key, f"direct:contact:{cid}", f"phone:{event.number}"]
        if not _safe(item, event.number) or not (claim := await self.writer._reserve(keys)):
            return False
        async with claim:
            if await self.writer._known_lead(keys) not in (None, lid):
                return False

            async def current():
                return await route() == lid

            if not await self._save(item, event.number, verify=current):
                return False
            # No new deal, acceptance, merge, or permanent identity binding is needed.
            log.info("IG Direct existing contact phone confirmed")
            return True

    async def _process(self, item, pending, by_name):
        if not _safe(item):
            return
        target = item
        senders = by_name.get(item.username, [])
        if not item.sender and senders:
            if len(senders) != 1:
                return
            item = replace(item, sender=senders[0])
        matched = [e for e in pending if e.key in item.keys and item.created and e.received >= item.created - 30]
        numbers = {e.number for e in matched}
        if len(numbers) > 1 or "" in numbers:
            return
        offered = source.numbers(item.text)
        if len(offered) > 1:
            return
        number = next(iter(offered), "")
        if number and numbers and number not in numbers:
            return
        if not number:
            number = next(iter(numbers), "")
        if not number:
            number = await self._profile(item)
        if not number or not _safe(item, number):
            return
        keys = [*item.keys, f"phone:{number}"]
        if item.sender:
            keys.append("ext:ig:" + item.sender)
        claim = await self.writer._reserve(keys)
        if not claim:
            return
        async with claim:
            if await self.writer._known_lead(keys) not in (None, item.lead):
                return
            if not await self._promote(target, item, number, claim):
                return
        if item.sender and item.created:
            await self._attach_card(item.sender, number, item.lead, item.created)
        await direct_recovery.forget(self.writer, claim.post)
        for event in matched:
            await asyncio.to_thread(events.done, event)
        log.info("IG Direct accepted lead=%s", item.lead)

    async def _attach_card(self, sender, phone, lid, since):
        from ..leads import ready_leads

        await self.writer._sql(ready_leads._SCHEMA)
        await self.writer._sql(
            """UPDATE ready_leads SET amo_id=? WHERE client_id=? AND phone=? AND amo_id IS NULL
               AND created_at>=? AND state IN ('open','claimed')""",
            [lid, sender, phone, since - 30],
        )

    async def _profile(self, item):
        if not self.graph.configured:
            return ""
        now = time.monotonic()
        key = (item.uid, item.sender, item.username)
        if self.probes >= 15 or _retry_after.get(key, 0) > now:
            return ""
        self.probes += 1
        if len(_retry_after) >= 3000:
            _retry_after.clear()
        _retry_after[key] = now + 600
        name = item.username
        if item.sender:
            verified = await source.sender_handle(self.graph, item.sender)
            if not verified or (name and verified != name):
                return ""
            name = verified
        if not name:
            contact = await self.crm.get(f"/api/v4/contacts/{item.contact}")
            if contact.get("id") != item.contact or contact.get("is_deleted"):
                return ""
            name = source.contact_handle(contact)
        if not name or is_private_contact(username=name):
            _retry_after[key] = now + 6 * 3600
            return ""
        number = await source.profile_phone(self.graph, name)
        if not number:
            _retry_after[key] = now + 6 * 3600
        return number

    async def _current(self, target):
        return [row async for row in _rows(self.crm, target.uid)] == [target]

    async def _lead(self, lid):
        return await self.crm.get(f"/api/v4/leads/{lid}", {"with": "contacts"})

    async def _promote(self, target, item, number, claim):
        if not await self._current(target):
            return False
        if not await self._save(item, number, target):
            return False
        if not await self._current(target) or not _safe(item, number):
            return False
        await direct_recovery.remember(self.writer, item, claim)
        await claim.arm()
        try:
            receipt = await self.crm.accept(item.uid)
        except Exception:  # noqa: BLE001 - reconcile every uncertain POST
            # An interrupted POST may have succeeded. Reconcile the original lead only.
            if await self._current(target):
                await direct_recovery.forget(self.writer, claim.post)
                log.warning("IG Direct still unsorted lead=%s", item.lead)
                return False
        else:
            if (source.one_id(receipt, "leads") != item.lead
                    or source.one_id(receipt, "contacts") != item.contact):
                raise ValueError("Unconfirmed acceptance")
        lead = await self._lead(item.lead)
        if not _matches(lead, item.lead, item.contact) or lead["status_id"] != SALES_NEW_STATUS_ID:
            raise ValueError("Unconfirmed lead")
        await claim.bind(item.lead)
        return True

    async def _contact(self, cid):
        contact = await self.crm.get(f"/api/v4/contacts/{cid}")
        if (contact.get("id") != cid or contact.get("is_deleted")
                or source.stopped(contact.get("name") or "")):
            raise ValueError("Unsafe contact")
        return _values(contact)

    async def _save(self, item, number, target=None, verify=None):
        lead = await self._lead(item.lead)
        if not _matches(lead, item.lead, item.contact):
            return False
        if (await is_lead_marked_as_non_client(self.crm.amo, item.lead, lead))[0]:
            return False
        owner = await asyncio.to_thread(exact_contact, self.crm.amo, number)
        if owner and owner["id"] != item.contact:
            return False
        values = await self._contact(item.contact)
        known = {canonical(v["value"]) for v in values}
        if "" in known or any(is_excluded_phone(n) or is_private_contact(phone=n) for n in known):
            return False
        if number in known:
            return True
        if target and (known or not await self._current(target)):
            return False
        if not _matches(await self._lead(item.lead), item.lead, item.contact):
            return False
        if verify is not None and not await verify():
            return False
        if not _safe(item, number) or values != await self._contact(item.contact):
            return False
        keep = [{k: v[k] for k in ("value", "enum_id", "enum_code") if k in v} for v in values]
        field = {"field_code": "PHONE", "values": [*keep, {"value": number, "enum_code": "MOB"}]}
        await self.crm.write("PATCH", f"/api/v4/contacts/{item.contact}", {"custom_fields_values": [field]})
        saved = await self._contact(item.contact)
        return known | {number} == {canonical(v["value"]) for v in saved}

    async def _followup(self, event, lid):
        # Only previously confirmed Direct bindings may append a later customer-supplied phone.
        lead = await self._lead(lid)
        cid = source.one_id(lead, "contacts")
        if not cid or not _matches(lead, lid, cid):
            return False
        parts = event.key.split(":")
        if parts[1] == "chat" and int(parts[2]) != cid:
            return False
        sender = parts[2] if parts[1] == "ig" else ""
        item = source.Chat("", lid, cid, 0, "", sender, "", "")
        keys = [event.key, f"phone:{event.number}", f"direct:contact:{cid}"]
        if await self.writer._known_lead([keys[-1]]) != lid:
            return False
        if not _safe(item, event.number) or not (claim := await self.writer._reserve(keys)):
            return False
        async with claim:
            if await self.writer._known_lead(keys) != lid or not await self._save(item, event.number):
                return False
            await claim.arm()
            await claim.bind(lid)
            return True


async def run():
    if events.enabled():
        from src.database_pool import db_pool

        from .graph_client import InstagramGraphClient
        from .leadgen_router import _amocrm_instance

        amo = _amocrm_instance()
        crm = DirectCRM(amo, limiter=_LIMIT, max_retries=0)
        await _subscribe(crm)
        try:
            await decline_private(crm)
        except Exception as exc:  # noqa: BLE001 - never block intake for clients
            log.warning("IG Direct private decline deferred: %s", type(exc).__name__)
        await DirectIntake(crm, HunterWriter(amo, db_pool), InstagramGraphClient()).run()


async def _subscribe(crm):
    global _next_subscription_check, sees_replies
    if time.monotonic() < _next_subscription_check:
        return
    from src.api.routes.amocrm_integration import _amocrm_webhook_secret_configured

    from .direct_subscription import ensure_messages
    from .dm_policy import crm_reply_mode

    _next_subscription_check = time.monotonic() + 300
    wanted = ("add_message", "add_outgoing_message") if crm_reply_mode() else ("add_message",)
    try:
        ok = await ensure_messages(crm, _amocrm_webhook_secret_configured(), wanted)
        log.info("IG Direct inbound message subscription confirmed=%s", ok)
        sees_replies = ok and "add_outgoing_message" in wanted
        if ok:
            _next_subscription_check = time.monotonic() + 3600
    except Exception as exc:  # noqa: BLE001 - isolate provider failures
        log.warning("IG Direct subscription unavailable: %s", type(exc).__name__)


async def confirmed_note(writer, sender, number, details):
    """Do not open a competing deal while amoCRM is delivering its Instagram chat."""
    await writer.init()
    lid = await writer._known_lead([f"direct:ig:{sender}"])
    if not lid or await writer._known_lead([f"phone:{number}"]) != lid:
        return None
    crm = DirectCRM(writer.amocrm, limiter=_LIMIT)
    lead = await crm.get(f"/api/v4/leads/{lid}", {"with": "contacts"})
    cid = source.one_id(lead, "contacts")
    if not cid or not _matches(lead, lid, cid) or is_excluded_phone(number):
        return None
    if await writer._known_lead([f"direct:contact:{cid}"]) != lid:
        return None
    if is_private_contact(lead_id=lid, contact_id=cid, user_id=sender, phone=number):
        return None
    contact = await crm.get(f"/api/v4/contacts/{cid}")
    if contact.get("id") != cid or contact.get("is_deleted") or source.stopped(contact.get("name") or ""):
        return None
    if number not in {canonical(v["value"]) for v in _values(contact)}:
        return None
    if (await is_lead_marked_as_non_client(writer.amocrm, lid, lead))[0]:
        return None
    if details and not await asyncio.to_thread(writer.amocrm.add_lead_note, lid, f"[Instagram Direct] {details}"):
        return None
    return lid
