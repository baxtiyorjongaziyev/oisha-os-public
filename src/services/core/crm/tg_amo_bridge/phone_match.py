"""Validate an existing chat independently of phone search. Never rank ambiguous matches."""
from contextlib import asynccontextmanager
import json
import time

from .analyzer import CLOSED_STATUS_IDS, is_telegram_talk_origin, normalize_uz_phone
from .phone_enrichment import PhoneLinkHeld, _valid_id
from ..privacy_exclusions import is_private_contact
from ...leads import hunter_claims as claims


def _keys(phone, peer_id, username, cached):
    from ..phone_hunter.self_binding import _keys as binding_keys

    number = normalize_uz_phone(phone)
    if not number:
        raise PhoneLinkHeld
    old = (cached or {}).get("username")
    if is_private_contact(phone=number, user_id=peer_id, username=old,
                          contact_id=(cached or {}).get("linked_contact_id"),
                          lead_id=(cached or {}).get("linked_lead_id")):
        raise PhoneLinkHeld
    return list(dict.fromkeys(
        binding_keys(f"+{number}", peer_id, username) + binding_keys(f"+{number}", peer_id, old)
    ))


async def _preview(pool, keys):
    """Inspect claims without creating a schema, acquiring keys or renewing a lease."""
    from ...leads.hunter import _RESERVATION_TTL_SECONDS

    fields = await pool.execute("SELECT name FROM pragma_table_info('hunter_keys')")
    if not fields:
        return set()
    query = (
        "SELECT lead_id,reserved_at,claim_owner FROM hunter_keys WHERE key IN (SELECT value FROM json_each(?))"
        if any(row[0] == "claim_owner" for row in fields) else
        "SELECT lead_id,reserved_at,NULL FROM hunter_keys WHERE key IN (SELECT value FROM json_each(?))"
    )
    rows = await pool.execute(query, [json.dumps(keys)])
    result = set()
    for row in rows:
        lid, stamp, token = row[0], row[1], row[2]
        if token is not None and (stamp is None or token.startswith("post:")):
            raise PhoneLinkHeld
        if stamp is not None and stamp >= int(time.time()) - _RESERVATION_TTL_SECONDS:
            raise PhoneLinkHeld
        if lid is not None:
            result.add(_valid_id(lid))
    return result


async def _check_targets(crm, ids, permitted):
    from ..phone_hunter.self_binding import _require_closed

    for lid in ids:
        if is_private_contact(lead_id=lid):
            raise PhoneLinkHeld
    await _require_closed(crm, ids - set(permitted), None)


@asynccontextmanager
async def lease(merger, phone, permitted, *, peer_id=None, username=None, cached=None, preview=False):
    """Serialize risky work with Hunter. A chat link never changes a Hunter mapping."""
    from ...leads.hunter import HunterWriter

    pool = merger.store._db()
    keys = _keys(phone, peer_id, username, cached)
    if preview or merger.dry_run:
        await _check_targets(merger.crm, await _preview(pool, keys), permitted)
        yield None
        return
    writer = HunterWriter(merger.crm, pool)
    await writer._sql(claims.KEY_SCHEMA)
    await claims.ensure_schema(writer._sql)
    held = await writer._reserve(keys)
    if held is None:
        raise PhoneLinkHeld
    async with held:
        ids = {await writer._known_lead([key]) for key in keys}
        await _check_targets(merger.crm, ids - {None}, permitted)
        if peer_id and await merger.store.get_chat_link(peer_id) != cached:
            raise PhoneLinkHeld
        yield held


def _contact(row, number):
    from ..phone_hunter.self_binding import _numbers

    cid = _valid_id(row.get("id"))
    if is_private_contact(contact_id=cid) or number not in _numbers(row, cid):
        raise PhoneLinkHeld
    leads = row["_embedded"]["leads"]
    if not isinstance(leads, list):
        raise PhoneLinkHeld
    ids = {_valid_id(item["id"]) for item in leads}
    if len(ids) != len(leads) or any(is_private_contact(lead_id=lid) for lid in ids):
        raise PhoneLinkHeld
    return cid, ids


async def target(merger, rows, phone):
    """One contact and at most one open lead. Closed history cannot outrank an open lead."""
    if not isinstance(rows, list) or len(rows) != 1:
        raise PhoneLinkHeld
    cid, ids = _contact(rows[0], phone)
    profiles = await merger.build_profiles_for_contact(rows[0])
    if {p.lead_id for p in profiles} != ids or any(p.status_id <= 0 for p in profiles):
        raise PhoneLinkHeld
    candidates = [p for p in profiles if p.status_id not in CLOSED_STATUS_IDS] or profiles
    if len(candidates) > 1:
        raise PhoneLinkHeld
    return cid, candidates[0].lead_id if candidates else None, candidates


async def confirm_target(crm, phone, contact, cid, lid, profiles):
    from ..phone_hunter import self_binding as guard
    from ..phone_hunter.amo_binder import _fetch_lead_with_contacts

    fresh = await guard._match(crm, f"+{phone}")
    if not fresh or _contact(fresh, phone) != _contact(contact, phone):
        raise PhoneLinkHeld
    if lid:
        lead = await _fetch_lead_with_contacts(crm, lid)
        if guard._open(lead, lid) != (profiles[0].status_id not in CLOSED_STATUS_IDS):
            raise PhoneLinkHeld
        await guard._check_links(crm, fresh, lid)
        if lead["status_id"] not in CLOSED_STATUS_IDS:
            if guard.primary(lead, lid) != cid:
                raise PhoneLinkHeld
        elif cid not in {item["id"] for item in lead["_embedded"]["contacts"]}:
            raise PhoneLinkHeld


async def association(crm, chat_id, *, required=True):
    if not chat_id:
        if required:
            raise PhoneLinkHeld
        return None, None
    rows = await crm.get_contact_chats(chat_id=chat_id)
    if not isinstance(rows, list) or (required and not rows):
        raise PhoneLinkHeld
    cids, lids = set(), set()
    for row in rows:
        if row.get("chat_id") not in (None, chat_id):
            raise PhoneLinkHeld
        if row.get("origin") and not is_telegram_talk_origin(row["origin"]):
            raise PhoneLinkHeld
        cids.add(_valid_id(row.get("contact_id")))
        if str(row.get("entity_type")).lower() == "lead":
            lids.add(_valid_id(row.get("entity_id")))
    if len(cids) > 1 or len(lids) > 1:
        raise PhoneLinkHeld
    cid, lid = next(iter(cids), None), next(iter(lids), None)
    if is_private_contact(contact_id=cid, lead_id=lid):
        raise PhoneLinkHeld
    return cid, lid


async def confirm_chat(crm, chat_id, cid, lid):
    linked, deal = await association(crm, chat_id)
    if linked != cid or (deal and deal != lid):
        raise PhoneLinkHeld


async def _history(merger, peer, phone, cid, lid, expected=None):
    from ..phone_hunter.amo_binder import _fetch_lead_with_contacts
    from ..phone_hunter.self_binding import _details, _open

    receipt = await merger.store.get_merge_record(lid)
    if (not receipt or receipt["status"] != "linked_only" or receipt["source_contact_id"] != cid
            or receipt["tg_user_id"] != peer or receipt["phone"] != phone):
        raise PhoneLinkHeld
    other, old = receipt["target_contact_id"], receipt["target_lead_id"]
    if expected and expected != (other, old):
        raise PhoneLinkHeld
    source = await _fetch_lead_with_contacts(merger.crm, lid)
    links = {c["id"] for c in source["_embedded"]["contacts"]}
    if not _open(source, lid) or not {cid, other} <= links:
        raise PhoneLinkHeld
    actual, leads = _contact(await _details(merger.crm, other), phone)
    if actual != other or old not in leads or _open(await merger.crm.get_lead(old), old):
        raise PhoneLinkHeld


async def confirm_cached(merger, cached, phone, peer_id, username, history=None):
    from ..phone_hunter.self_binding import _details, _numbers

    cid, lid = cached["linked_contact_id"], cached.get("linked_lead_id")
    if cached.get("tg_user_id") != peer_id or cached.get("phone") != phone:
        raise PhoneLinkHeld
    await confirm_chat(merger.crm, cached.get("amo_chat_id"), cid, lid)
    contact = await _details(merger.crm, cid)
    numbers = _numbers(contact, cid)
    if lid and lid not in {item["id"] for item in contact["_embedded"]["leads"]}:
        raise PhoneLinkHeld
    if history or phone not in numbers:
        await _history(merger, peer_id, phone, cid, lid, history)
    async with lease(merger, phone, {lid}, peer_id=peer_id, username=username, cached=cached, preview=True):
        if await merger.store.get_chat_link(peer_id) != cached:
            raise PhoneLinkHeld


async def group_identity(store, phone, chat_id):
    """Also respect a held sender when the reconciler only received a phone and a chat ID."""
    await store.ensure()
    rows = await store._db().execute(
        """SELECT tg_user_id FROM tg_amo_chat_links
           WHERE phone IN (?,?) OR amo_chat_id=? LIMIT 2""", [phone, f"+{phone}", chat_id],
    )
    if len(rows) > 1:
        raise PhoneLinkHeld
    if not rows:
        return None, None
    peer = _valid_id(rows[0][0])
    cached = await store.get_chat_link(peer)
    if not cached or (cached.get("phone") and normalize_uz_phone(cached["phone"]) != phone):
        raise PhoneLinkHeld
    if chat_id and cached.get("amo_chat_id") not in (chat_id, None):
        raise PhoneLinkHeld
    return peer, cached


async def check_pair(merger, decision, phone, peer):
    from ..phone_hunter.amo_binder import _fetch_lead_with_contacts
    from ..phone_hunter.self_binding import _open
    from ..seller_field import SELLER_FIELD_ID, lead_seller_enum

    prior = await merger.store.get_merge_record(decision.source_lead_id)
    if prior:
        if (prior["phone"] != phone or prior["source_contact_id"] != decision.source_contact_id
                or prior["target_contact_id"] != decision.target_contact_id
                or prior["target_lead_id"] != decision.target_lead_id
                or (peer and prior["tg_user_id"] not in (None, peer))):
            raise PhoneLinkHeld
        if prior["status"] in {"merged", "linked_only", "conflict", "in_progress"}:
            return False

    sellers = set()
    for lid, cid, active in (
        (decision.source_lead_id, decision.source_contact_id, True),
        (decision.target_lead_id, decision.target_contact_id, decision.action != "link_only"),
    ):
        lead = await _fetch_lead_with_contacts(merger.crm, lid)
        if _open(lead, lid) != active or cid not in {c["id"] for c in lead["_embedded"]["contacts"]}:
            raise PhoneLinkHeld
        value = lead_seller_enum(lead)
        if not value and any(f.get("field_id") == SELLER_FIELD_ID for f in lead.get("custom_fields_values") or []):
            raise PhoneLinkHeld
        sellers.add(value)
    if len(sellers) > 1:
        raise PhoneLinkHeld
    return True


@asynccontextmanager
async def pair_lease(merger, decision, phone, chat_id, tg_user_id, username):
    """Acquire inside ordered deal locks so identical retries read the first receipt."""
    if tg_user_id:
        peer, cached = tg_user_id, await merger.store.get_chat_link(tg_user_id)
    else:
        peer, cached = await group_identity(merger.store, phone, chat_id)
    allowed = {decision.source_lead_id, decision.target_lead_id}
    async with lease(merger, phone, allowed, peer_id=peer, username=username, cached=cached) as held:
        if await check_pair(merger, decision, phone, peer):
            if cached:
                if (cached.get("linked_lead_id") not in (None, decision.source_lead_id)
                        or cached.get("linked_contact_id") not in (None, decision.source_contact_id)
                        or cached.get("amo_chat_id") not in (None, chat_id)):
                    raise PhoneLinkHeld
                await confirm_chat(merger.crm, chat_id, decision.source_contact_id, decision.source_lead_id)
            if held:
                await held.arm()
        yield
