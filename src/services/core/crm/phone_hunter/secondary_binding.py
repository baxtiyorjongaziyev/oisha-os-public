"""Third-party numbers must never establish a Telegram sender's identity."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import re

import requests

from ..amocrm.chats import AmoCRMChatsMixin
from ..seller_field import lead_seller_enum
from . import self_binding as guard
from .context_extractor import OWNER_DEAL_CONTACT, OWNER_OTHER_CARD
from .self_binding import UnsafeLink, claims, digits


def _name(value):
    return " ".join((value or "").casefold().split())


def _contains(title, query):
    return bool(re.search(r"(?<!\w)" + re.escape(_name(query)) + r"(?!\w)", _name(title)))


async def _search(crm, query):
    # search_leads suppresses HTTP errors and drops pagination metadata.
    if hasattr(crm, "_authed_request"):
        resp = await crm._authed_request(
            requests.get, crm.base_url + "/api/v4/leads", timeout=25,
            params={"query": query, "limit": 250, "with": "contacts"},
        )
        if resp is None or resp.status_code != 200:
            raise UnsafeLink
        data = resp.json()
        if data.get("_links", {}).get("next") is not None:
            raise UnsafeLink
        rows = data["_embedded"]["leads"]
    else:
        rows = await crm.search_leads(query, limit=250)
    if not isinstance(rows, list) or len(rows) >= 250:
        raise UnsafeLink
    return [r for r in rows if guard._open(r, r["id"])]


async def _unique(crm, query):
    hits = [r for r in await _search(crm, query) if _contains(r.get("name"), query)]
    if len(hits) != 1:
        raise UnsafeLink
    return hits[0]


async def _lead(crm, lid):
    if hasattr(crm, "_authed_request"):
        resp = await crm._authed_request(
            requests.get, f"{crm.base_url}/api/v4/leads/{lid}", params={"with": "contacts"}, timeout=25,
        )
        if resp is None or resp.status_code != 200:
            raise UnsafeLink
        item = resp.json()
    else:
        item = await crm.get_lead(lid)
    if not guard._open(item, lid):
        raise UnsafeLink
    return item


async def target(crm, hint, name):
    if (min(len(_name(hint)), len(_name(name))) < 3 or _name(hint) == _name(name)
            or not all(any(c.isalpha() for c in part) for part in (hint, name))):
        raise UnsafeLink
    first = await _unique(crm, hint)
    second = await _unique(crm, name)
    lid = first["id"]
    item = await _lead(crm, lid)
    cid = guard.primary(item, lid)
    if (not cid or second["id"] != lid or guard.primary(first, lid) != cid
            or guard.primary(second, lid) != cid
            or not all(_contains(item["name"], q) for q in (hint, name))):
        raise UnsafeLink
    return item


async def _sender_id(writer, keys, bridge, sender_id):
    stable = await writer._known_lead(keys[:1])
    cached = await bridge.get_chat_link(sender_id) if bridge is not None else None
    linked = cached.get("linked_lead_id") if cached else None
    lid = guard._id(stable if stable is not None else linked)
    if linked is not None and guard._id(linked) != lid:
        raise UnsafeLink
    if await writer._known_lead(keys) not in (None, lid):
        raise UnsafeLink
    cached = cached or {}
    if guard._id(cached.get("tg_user_id", sender_id)) != sender_id:
        raise UnsafeLink
    return lid, cached.get("linked_contact_id"), cached.get("phone")


@asynccontextmanager
async def _sender(crm, pool, bridge, sender_id, username, phone):
    guard._id(sender_id)
    user = guard.normalize_username(username)
    if pool is None:
        # Standalone adapters have no registry. Never trust a title or name substring.
        if hasattr(crm, "_load_token") or hasattr(crm, "_authed_request") or bridge is not None or not user:
            raise UnsafeLink
        tag = "tg:@" + user
        rows = [r for r in await _search(crm, tag)
                if any(_name(t["name"]) == tag for t in r["_embedded"]["tags"])]
        if len(rows) != 1:
            raise UnsafeLink
        yield await _lead(crm, rows[0]["id"]), None
        return
    writer = guard.HunterWriter(crm, pool)
    await writer._sql(claims.KEY_SCHEMA)
    await claims.ensure_schema(writer._sql)
    keys = [f"ext:tg:{sender_id}"] + ([f"user:{user}"] if user else [])
    claim = await writer._reserve(keys)
    if not claim:
        raise claims.LeaseLost
    try:
        evidence = await _sender_id(writer, keys, bridge, sender_id)
        lid, cid, registered = evidence
        origin = await _lead(crm, lid)
        if cid is not None and guard._id(cid) != guard.primary(origin, lid):
            raise UnsafeLink
        if registered and digits(registered) in ("", digits(phone)):
            raise UnsafeLink

        async def confirm():
            if await _sender_id(writer, keys, bridge, sender_id) != evidence:
                raise UnsafeLink
            await claim.arm()

        yield origin, confirm
    finally:
        # These keys are only read. Only the phone claim fences an uncertain write.
        await claim.release()


def _members(lead):
    rows = lead["_embedded"]["contacts"]
    ids = {guard._id(r["id"]) for r in rows}
    if not ids or not isinstance(rows, list) or len(ids) != len(rows):
        raise UnsafeLink
    return ids


def _exclusive(crm, contact, lid):
    links = contact.get("_embedded", {}).get("leads")
    if links is None and not hasattr(crm, "_load_token") and "_embedded" not in contact:
        return
    if not isinstance(links, list) or len(links) != 1 or guard._id(links[0]["id"]) != lid:
        raise UnsafeLink


async def _plan(crm, lead, phone, name, display, other):
    lid = lead["id"]
    members = _members(lead)
    primary = guard.primary(lead, lid)
    number = digits(phone)
    if not number or not primary or (other and len(members) != 1):
        raise UnsafeLink
    match = await guard._match(crm, phone)
    match_id = None
    if match is not None:
        match_id = guard._id(match["id"])
        if match_id not in members or number not in guard._numbers(match, match_id):
            raise UnsafeLink
        _exclusive(crm, match, lid)
    for cid in members:
        detail = await guard._details(crm, cid)
        numbers = guard._numbers(detail, cid)
        present = number in numbers
        if present != (match_id == cid) or any(n != number and n[-9:] == number[-9:] for n in numbers):
            raise UnsafeLink
        if other:
            _exclusive(crm, detail, lid)
            if _name(detail.get("name")) != _name(name) or (numbers and numbers != {number}):
                raise UnsafeLink
        else:
            same_person = _name(detail.get("name")) in {_name(name), _name(display)}
            if present:
                _exclusive(crm, detail, lid)
                if cid == primary or not same_person:
                    raise UnsafeLink
            elif same_person:
                raise UnsafeLink
    return match_id, primary if other else None


def _same_lead(before, after, added=None):
    lid = before["id"]
    expected = _members(before) | ({added} if added else set())
    if (_members(after) != expected or guard.primary(after, lid) != guard.primary(before, lid)
            or lead_seller_enum(after) != lead_seller_enum(before)
            or _name(after.get("name")) != _name(before.get("name"))):
        raise UnsafeLink


@asynccontextmanager
async def _claim(crm, pool, lead, phone, other):
    if pool is None:
        yield None, None
        return
    # Distinct senders can name the same person with different numbers concurrently.
    writer = guard.HunterWriter(crm, pool)
    key = "phone:" + phone
    resource = f"secondary-contact:{guard.primary(lead, lead['id'])}" if other else f"secondary-lead:{lead['id']}"
    held = await writer._reserve([key, resource])
    if not held:
        raise claims.LeaseLost
    async with held:
        previous = await writer._known_lead([key])
        if previous not in (None, lead["id"]):
            raise UnsafeLink
        yield held, previous


class _ChangedBeforePatch(UnsafeLink):
    """The final contact GET rejected the change before the client sent a PATCH."""


def _empty_target(crm, detail, lid, cid, name):
    try:
        _exclusive(crm, detail, lid)
        if _name(detail.get("name")) != _name(name) or guard._numbers(detail, cid):
            raise UnsafeLink
    except Exception as exc:
        raise _ChangedBeforePatch from exc


async def _add_phone(crm, lid, cid, phone, name):
    def check(detail):
        _empty_target(crm, detail, lid, cid, name)

    if isinstance(crm, AmoCRMChatsMixin):
        ok = await crm.add_phone_to_contact_async(cid, phone, check_before_patch=check)
    else:
        check(await guard._details(crm, cid))
        ok = await crm.add_phone_to_contact_async(cid, phone)
    if not ok:
        raise claims.UnconfirmedWrite
    return cid, "added_to_contact"


async def _create(crm, lead, phone, display):
    kwargs = {"strict_receipt": True} if hasattr(crm, "_load_token") else {}
    cid = guard._id(await asyncio.to_thread(crm.create_contact, display, phone, **kwargs))
    if cid in _members(lead):
        raise UnsafeLink
    detail = await guard._details(crm, cid)
    if guard._numbers(detail, cid) != {digits(phone)} or _name(detail.get("name")) != _name(display):
        raise UnsafeLink
    if hasattr(crm, "_load_token") or "_embedded" in detail:
        if detail["_embedded"]["leads"] != []:
            raise UnsafeLink
    _same_lead(lead, await _lead(crm, lead["id"]))
    if not await crm.link_contact_to_lead_async(lead["id"], cid):
        raise claims.UnconfirmedWrite
    return cid, "created_and_linked"


async def _apply(crm, pool, origin, lead, confirm, item, phone, display):
    lid = lead["id"]
    other = item.owner_kind == OWNER_OTHER_CARD
    async with _claim(crm, pool, lead, phone, other) as (held, previous):
        present, edit = await _plan(crm, lead, phone, item.person_name, display, other)
        if present:
            return lid, present, "already_present"
        if previous is not None:
            raise UnsafeLink
        if other:
            fresh_origin = await _lead(crm, origin["id"])
            if lead_seller_enum(fresh_origin) != lead_seller_enum(origin):
                raise UnsafeLink
        _same_lead(lead, await _lead(crm, lid))
        if confirm:
            await confirm()
        if held:
            await held.arm()
        try:
            if edit:
                cid, action = await _add_phone(crm, lid, edit, phone, item.person_name)
            else:
                cid, action = await _create(crm, lead, phone, display)
            _same_lead(lead, await _lead(crm, lid), cid)
            detail = await guard._details(crm, cid)
            expected_name = item.person_name if edit else display
            if (_name(detail.get("name")) != _name(expected_name)
                    or guard._numbers(detail, cid) != {digits(phone)}):
                raise UnsafeLink
            _exclusive(crm, detail, lid)
        except _ChangedBeforePatch:
            if held:
                await held.release()
            raise
        except Exception as exc:
            raise claims.UnconfirmedWrite from exc
        return lid, cid, action


async def bind(crm, pool, bridge, sender_id, username, item, phone, display, expected=None):
    if (item.owner_kind not in (OWNER_OTHER_CARD, OWNER_DEAL_CONTACT) or not _name(item.person_name)
            or item.confidence != "high"):
        raise UnsafeLink
    async with _sender(crm, pool, bridge, sender_id, username, phone) as (origin, confirm):
        lead = origin
        if item.owner_kind == OWNER_OTHER_CARD:
            lead = await target(crm, item.target_hint, item.person_name)
            seller = lead_seller_enum(origin)
            if (lead["id"] == origin["id"] or lead_seller_enum(lead) != seller
                    or (pool is not None and seller is None)):
                raise UnsafeLink
        if expected is not None and expected != lead["id"]:
            raise UnsafeLink
        return await _apply(crm, pool, deepcopy(origin), deepcopy(lead), confirm, item, phone, display)
