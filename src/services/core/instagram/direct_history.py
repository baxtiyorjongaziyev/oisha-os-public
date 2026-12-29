"""One-off reconciliation of incoming Direct messages with existing amoCRM contacts."""
from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from ..crm.amocrm.phone_lookup import AmbiguousPhone, exact_contact
from ..crm.amocrm_pipeline_config import SALES_PIPELINE_ID
from ..crm.non_client_filter import is_lead_marked_as_non_client
from ..crm.team_roster import find_staff
from ..leads.hunter_identities import IdentityConflict
from . import direct_sources as source
from . import history_archive, history_chats
from .direct_intake import _safe, _values
from .history_archive import Inbox
from .leadgen_phone import canonical


@dataclass(frozen=True)
class Match:
    chat: source.Chat
    number: str
    via_name: bool = False

    @property
    def keys(self):
        item = self.chat
        keys = [k for k in item.keys if k != "direct:uid:"]
        if item.sender:
            keys.append("ext:ig:" + item.sender)
        return [*keys, "phone:" + self.number]


def _pairs(inboxes, chats, stats):
    """Join only an explicit IGSID or a unique structured handle. Reject disagreement."""
    names = defaultdict(set)
    for sender, box in inboxes.items():
        for name in box.names:
            names[name].add(sender)
    matches, used = [], set()
    for item in chats:
        senders = names[item.username].copy()
        if item.sender:
            senders.add(item.sender)
        used.update(senders)
        evidence = Inbox()
        evidence.add(item.text)
        if evidence.numbers:
            stats["unsorted_phones"] += 1
        if len(senders) > 1:
            stats["ambiguous"] += 1
            continue
        sender = next(iter(senders), "")
        box = inboxes.get(sender, Inbox())
        numbers = box.numbers | evidence.numbers
        if not numbers:
            continue
        if (len(numbers) > 1 or box.blocked or evidence.blocked or len(box.names) > 1
                or box.leads - {item.lead} or (item.username and box.names - {item.username})):
            stats["ambiguous"] += 1
            continue
        target = replace(item, sender=sender, username=item.username or next(iter(box.names), ""))
        matches.append(Match(target, numbers.pop(), bool(sender and not item.sender)))
    return matches, used


def _unambiguous(matches, duplicate, stats):
    indexes = Counter((field, getattr(m.chat, field)) for m in matches
                      for field in ("contact", "lead", "sender") if getattr(m.chat, field))
    phones = Counter(m.number for m in matches)
    for m in matches:
        if (m.number in duplicate or phones[m.number] > 1 or
                any(indexes[field, getattr(m.chat, field)] > 1 for field in ("lead", "contact", "sender"))):
            stats["ambiguous"] += 1
            continue
        yield m


def _linked(lead, item):
    # A finished sale may still have a missing contact phone. Never reopen the lead.
    return (lead.get("id") == item.lead and lead.get("pipeline_id") == SALES_PIPELINE_ID
            and not lead.get("is_deleted") and type(lead.get("status_id")) is int
            and lead["status_id"] > 0 and source.one_id(lead, "contacts") == item.contact)


def _fields(values, number):
    keep = [{k: v[k] for k in ("value", "enum_id", "enum_code") if k in v} for v in values]
    return {"custom_fields_values": [{"field_code": "PHONE",
            "values": [*keep, {"value": number, "enum_code": "WORK"}]}]}


class History:
    def __init__(self, crm, writer, graph, stats):
        self.crm, self.writer, self.graph, self.stats = crm, writer, graph, stats
        self.excluded = set()

    async def run(self, *, apply=False):
        inboxes = await asyncio.to_thread(history_archive.collect, self.graph, self.stats)
        await history_archive.gather_logs(inboxes, self.stats, self.writer.pool, self.graph.instagram_account_id)
        chats = await history_chats.collect(self.crm, self.stats, self.excluded)
        if any(c.username for c in chats):
            await self._names(inboxes)
        await self.process(inboxes, chats, apply=apply)

    async def _names(self, inboxes):
        failures = 0
        for sender, box in inboxes.items():
            if box.names or box.blocked or len(box.numbers) != 1:
                continue
            probe = source.Chat("", 0, 0, 0, "", sender, "", "")
            if failures >= 5 or not self.graph.configured:
                self.stats["lookup_skipped"] += 1
                continue
            if _safe(probe, next(iter(box.numbers))):
                name = await source.sender_handle(self.graph, sender)
                if name:
                    box.names.add(name)
                    failures = 0
                else:
                    failures += 1
                    self.stats["name_error"] += 1

    async def process(self, inboxes, chats, *, apply=False):
        self.stats["senders"] += sum(bool(box.messages) for box in inboxes.values())
        self.stats["senders_with_phone"] += sum(bool(box.numbers) for box in inboxes.values())
        seen = Counter(n for box in inboxes.values() for n in box.numbers | box.held_numbers)
        self.stats["unique_phones"] += len(set(seen) | {n for c in chats for n in source.numbers(c.text)})
        duplicate = {n for n in seen if seen[n] > 1}
        matches, used = _pairs(inboxes, chats, self.stats)
        for sender, box in inboxes.items():
            if sender in used or not box.numbers:
                continue
            if box.blocked or len(box.numbers) != 1 or len(box.names) > 1 or box.numbers & duplicate:
                self.stats["ambiguous"] += 1
                continue
            try:
                bound = await self._bound(sender, box)
                if bound:
                    matches.append(bound)
            except IdentityConflict:
                self.stats["conflict"] += 1
            except Exception:  # noqa: BLE001 - isolate one failed read
                self.stats["lookup_error"] += 1
        for match in _unambiguous(matches, duplicate, self.stats):
            self.stats["matched"] += 1
            try:
                status = await self._attempt(match, apply)
            except (IdentityConflict, AmbiguousPhone):
                status = "conflict"
            except Exception:  # noqa: BLE001 - never log payload or sender data
                status = "check_error"
            self.stats[status] += 1

    async def _lead(self, lid):
        return await self.crm.get(f"/api/v4/leads/{lid}", {"with": "contacts"})

    async def _bound(self, sender, box):
        """Historic request IDs and phone search alone cannot authorize a write."""
        number = next(iter(box.numbers))
        item = source.Chat("", 0, 0, 0, "", sender, next(iter(box.names), ""), "")
        if not _safe(item, number):
            self.stats["excluded"] += 1
            return None
        lid = await self.writer._known_lead([f"direct:ig:{sender}"])
        if lid and (box.leads - {lid} or ("leads", lid) in self.excluded):
            raise IdentityConflict
        if lid:
            cid = source.one_id(await self._lead(lid), "contacts")
            if cid and await self.writer._known_lead([f"direct:contact:{cid}"]) == lid:
                return Match(replace(item, contact=cid, lead=lid), number)
        # Report an exact phone hit separately from a verified customer-card match.
        if hasattr(self.crm, "limiter"):
            await self.crm.limiter.wait()
        existing = await asyncio.to_thread(exact_contact, self.crm.amo, number)
        self.stats["unlinked_present" if existing else "unlinked_missing"] += 1
        return None

    async def _attempt(self, match, apply):
        item, number = match.chat, match.number
        if (("leads", item.lead) in self.excluded or ("contacts", item.contact) in self.excluded
                or not _safe(item, number) or find_staff(number)):
            return "excluded"
        if (not item.uid or match.via_name) and any(
                self.stats[k] for k in ("contact_error", "talks_error", "unsorted_error")):
            return "unverified"
        if match.via_name and await source.sender_handle(self.graph, item.sender) != item.username:
            return "unverified"
        if not apply:
            return await self._check(match, apply=False)
        claim = await self.writer._reserve(match.keys)
        if not claim:
            return "busy"
        async with claim:
            # This job never rebinds Hunter or posts a lead. Release temporary leases on exit.
            return await self._check(match, apply=True)

    async def _contact(self, item):
        row = await self.crm.get(f"/api/v4/contacts/{item.contact}")
        if (row.get("id") != item.contact or row.get("is_deleted") or source.stopped(row.get("name") or "")
                or "custom_fields_values" not in row):
            raise IdentityConflict
        handle = history_chats.contact_handle(row, strict=True)
        if handle and item.username and handle != item.username:
            raise IdentityConflict
        return row

    async def _current(self, match, contact):
        item = match.chat
        if not item.uid:
            if not item.chat:
                return (await self.writer._known_lead([f"direct:contact:{item.contact}"]) == item.lead
                        and await self.writer._known_lead([f"direct:ig:{item.sender}"]) == item.lead)
            if not item.username or history_chats.contact_handle(contact) != item.username:
                return False
            talks = await history_chats._read(self.crm, history_chats._TALKS, {"filter[contact_id]": item.contact})
            routes = {(t.lead, t.contact, t.chat) for t in map(history_chats._talk, talks) if t}
            return routes == {(item.lead, item.contact, item.chat)}
        filters = {"filter[uid]": item.uid, "filter[category][]": "chats", "filter[pipeline_id]": SALES_PIPELINE_ID}
        rows = await history_chats._read(self.crm, history_chats._UNSORTED, filters)
        if len(rows) != 1 or not (live := history_chats._incoming(rows[0])):
            return False
        return (live.uid == item.uid and live.lead == item.lead and live.contact == item.contact
                and live.created == item.created and live.text == item.text and live.chat == item.chat
                and live.sender == ("" if match.via_name else item.sender)
                and (not live.username or live.username == item.username)
                and (not match.via_name or (live.username or history_chats.contact_handle(contact)) == item.username))

    async def _check(self, match, apply):
        item, number = match.chat, match.number
        if await self.writer._known_lead(match.keys) not in (None, item.lead):
            return "conflict"
        lead = await self._lead(item.lead)
        if not _linked(lead, item):
            return "unverified"
        contact = await self._contact(item)
        values = _values(contact)
        known = {canonical(v["value"]) for v in values}
        if "" in known or not all(_safe(item, n) for n in known):
            return "excluded"
        if not await self._current(match, contact):
            return "unverified"
        if number in known:
            return "already"
        if (await is_lead_marked_as_non_client(self.crm.amo, item.lead, lead))[0]:
            return "excluded"
        owner = await asyncio.to_thread(exact_contact, self.crm.amo, number)
        if owner and owner["id"] != item.contact:
            return "conflict"
        if not apply:
            return "eligible"
        if not _linked(await self._lead(item.lead), item) or not _safe(item, number):
            return "unverified"
        if not await self._current(match, contact):
            return "changed"
        current = await self._contact(item)
        if (_values(current) != values or history_chats.contact_handle(contact) != history_chats.contact_handle(current)
                or not _safe(item, number)):
            return "changed"
        return await self._append(item, number, values, known)

    async def _append(self, item, number, values, known):
        path = f"/api/v4/contacts/{item.contact}"
        try:
            await self.crm.write("PATCH", path, _fields(values, number))
        except Exception:  # noqa: BLE001 - a timeout may be a successful write
            self.stats["patch_error"] += 1
        try:
            saved = _values(await self._contact(item))
            if (known | {number} == {canonical(v["value"]) for v in saved}
                    and _linked(await self._lead(item.lead), item)):
                return "updated"
        except Exception:  # noqa: BLE001 - never blindly repeat
            return "unconfirmed"
        return "unconfirmed"
