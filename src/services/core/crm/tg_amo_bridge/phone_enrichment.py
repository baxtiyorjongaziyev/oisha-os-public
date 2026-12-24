"""Verify Telegram and contact ownership before publishing a chat phone."""
from __future__ import annotations

import logging
import re

from .analyzer import contact_phones, is_internal_team_phone, normalize_uz_phone
from ..privacy_exclusions import is_private_contact

logger = logging.getLogger("TgAmoBridge.phone_enrichment")


class PhoneLinkHeld(Exception):
    """Do not publish, fall back to the profile, or forward to an uncertain target."""


def _matches_username(contact, username):
    needle = username.lstrip("@").strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{4,32}", needle):
        return False
    token = re.compile(rf"(?<![\w.@/])(?:@|(?:https?://)?t\.me/){needle}(?!\w)", re.I)
    if token.search(str(contact.get("name") or "")):
        return True
    for field in contact.get("custom_fields_values") or []:
        for item in field.get("values") or []:
            text = str(item.get("value") or "").strip()
            if token.search(text):
                return True
    return False


async def username_contact(crm, username):
    from ..amocrm import phone_lookup

    with phone_lookup.checked_writes():
        rows = await crm.find_contacts_by_query_async(username.lstrip("@"))
    # The legacy search returns at most 25 records, with no continuation token.
    if not isinstance(rows, list) or len(rows) >= 25:
        raise PhoneLinkHeld
    matches = [row for row in rows if _matches_username(row, username)]
    if not matches:
        return None
    if len(matches) != 1 or matches[0].get("is_deleted"):
        raise PhoneLinkHeld
    result = matches[0]
    if is_private_contact(contact_id=_valid_id(result.get("id"))):
        raise PhoneLinkHeld
    return result


async def username_phone(crm, username):
    if username and crm and hasattr(crm, "find_contacts_by_query_async"):
        try:
            contact = await username_contact(crm, username)
            phones = contact_phones(contact) if contact else []
            if len(phones) > 1:
                return "", "phone_binding_review"
            if phones and not is_internal_team_phone(phones[0]):
                return phones[0], "amocrm_username"
        except Exception as exc:
            logger.warning("[TG-AMO] Username verification held: %s", type(exc).__name__)
            return "", "phone_binding_review"
    return "", ""


def _valid_id(value):
    if type(value) is not int or value <= 0:
        raise PhoneLinkHeld
    return value


def _unique(values):
    ids = {_valid_id(value) for value in values if value is not None}
    if len(ids) > 1:
        raise PhoneLinkHeld
    return next(iter(ids), None)


async def _target(crm, pool, peer_id, cached, chat_id, username):
    from ...leads.hunter_identities import binding

    previous = cached or {}
    cids = [previous.get("linked_contact_id")]
    lids = [previous.get("linked_lead_id")]
    if chat_id:
        links = await crm.get_contact_chats(chat_id=chat_id)
        if not links:
            raise PhoneLinkHeld
        for row in links:
            if row.get("chat_id") not in (None, chat_id):
                raise PhoneLinkHeld
            cids.append(_valid_id(row.get("contact_id")))
            if str(row.get("entity_type")).lower() == "lead":
                lids.append(_valid_id(row.get("entity_id")))
    elif not any(cids + lids) and username and hasattr(crm, "find_contacts_by_query_async"):
        contact = await username_contact(crm, username)
        if contact:
            cids.append(contact["id"])
            lids.extend(_valid_id(row["id"]) for row in (contact.get("_embedded") or {}).get("leads", []))

    cid, lid = _unique(cids), _unique(lids)
    if not lid and cid:
        details = await crm.get_contact_details_async(cid, cache_ttl_seconds=0)
        if not details or details.get("id") != cid:
            raise PhoneLinkHeld
        lid = _unique(_valid_id(row["id"]) for row in details["_embedded"]["leads"])
        if not lid:
            raise PhoneLinkHeld
    # On a fresh bridge there are no sender bindings yet. reserve() initializes
    # the table on the first write. A dry run must leave it absent.
    if not lid and await pool.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hunter_keys'"):
        lid = await binding(pool.execute, [f"ext:tg:{peer_id}"])
    if is_private_contact(contact_id=cid, lead_id=lid):
        raise PhoneLinkHeld
    return cid, lid


async def _inspect(crm, lid, expected, phone):
    from ..phone_hunter import self_binding as guard
    from ..phone_hunter.amo_binder import _fetch_lead_with_contacts

    cid = None
    if lid:
        cid = guard.primary(await _fetch_lead_with_contacts(crm, lid), lid)
        if expected is not None and cid != expected:
            raise PhoneLinkHeld
        if is_private_contact(contact_id=cid, lead_id=lid):
            raise PhoneLinkHeld
    return cid, await guard.contact_status(crm, lid, cid, phone)


async def _publish(crm, store, peer_id, phone, cached, username, client_name, expected, lid):
    from ..phone_hunter import self_binding as guard
    from ..phone_hunter.amo_binder import _fetch_lead_with_contacts

    async with guard.reserve(crm, store._db(), store, lid, phone, peer_id, username) as held:
        cid, present = await _inspect(crm, lid, expected, phone)
        if await store.get_chat_link(peer_id) != cached:
            raise PhoneLinkHeld
        if lid:
            await held.arm()
            if not present:
                cid, _ = await guard.attach(crm, lid, cid, client_name, phone)
                if guard.primary(await _fetch_lead_with_contacts(crm, lid), lid) != cid:
                    raise PhoneLinkHeld
            await held.record(lid)
        if not await store.publish_phone(peer_id, cached, phone[1:], username, cid, lid):
            raise PhoneLinkHeld
        return cid, present


async def enrich_contact_phone_from_context(
    crm, store, *, peer_id, phone, phone_source, cached, amo_chat_id, username,
    client_name, dry_run=False,
):
    """Return an empty tuple of IDs only for a verified absence of a target."""
    norm = normalize_uz_phone(phone)
    if not norm or is_internal_team_phone(norm) or is_private_contact(
        user_id=peer_id, phone=norm, username=username,
    ):
        raise PhoneLinkHeld
    if (cached or {}).get("tg_user_id", peer_id) != _valid_id(peer_id):
        raise PhoneLinkHeld
    if (cached or {}).get("amo_chat_id") != amo_chat_id:
        raise PhoneLinkHeld
    formatted = f"+{norm}"
    expected, lid = await _target(crm, store._db(), peer_id, cached, amo_chat_id, username)
    if dry_run:
        cid, _ = await _inspect(crm, lid, expected, formatted)
        return bool(cid), cid, lid

    cid, present = await _publish(crm, store, peer_id, formatted, cached, username, client_name, expected, lid)
    if lid and not present and hasattr(crm, "add_lead_note_async"):
        note = (
            "Suhbat kontekstidan telefon raqami avtomatik aniqlandi va "
            f"kontakt kartochkasiga qoʻshildi: {formatted} "
            f"(manba: {phone_source}, mijoz: {client_name}, tg_id: {peer_id})."
        )
        try:
            await crm.add_lead_note_async(lid, note)
        except Exception as exc:
            logger.warning("[TG-AMO] Optional phone note skipped: %s", type(exc).__name__)
    return bool(cid), cid, lid
