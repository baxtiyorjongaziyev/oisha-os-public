"""Duplicate preflight for manual leads. A shared number is a review signal only."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import closing

from src.api.crm.navigation import INBOX
from src.api.rbac import Principal, Role
from src.services.core.crm.parallel import duplicates, phone_guard, runtime
from src.services.core.crm.parallel.read_guard import ReadsBlocked
from src.services.core.crm.seller_field import SELLER_FIELD_ID
from src.services.core.leads import callback_receipts as receipts
from src.services.core.leads import callback_roster


def can_open_inbox(principal):
    if principal.role is not Role.SELLER or principal.auth_type != "session":
        return False
    if not principal.path_prefix:
        return True
    prefixes = [value.strip() for value in principal.path_prefix.split(",") if value.strip()]
    return any(INBOX == p or INBOX.startswith(p + "/") for p in prefixes)


def _visible_number(principal: Principal, number: str) -> bool | None:
    owner = (principal.role is Role.OWNER and principal.auth_type in ("session", "trusted_proxy")
             and not principal.path_prefix)
    key = None
    if not owner:
        if not can_open_inbox(principal):
            return False
        # Resolve access before looking for a number. A missing roster cannot be used
        # to learn whether a particular customer (or even the first request) exists.
        sellers = callback_roster.directory()
        if not sellers and runtime.enabled():
            return None
        key = next((s.key for s in sellers.values() if s.subject == principal.subject), None)
        if not key:
            return False
    try:
        db = receipts.reader()
    except FileNotFoundError:
        # No receipt database exists until the first accepted website request.
        return False
    with closing(db):
        db.execute("BEGIN")
        return receipts.has_unresolved_number(db, number, seller_key=key)


async def website_match(principal: Principal | None, phone: str) -> bool | None:
    if principal is None:
        return False
    number = duplicates.digits(phone)
    if not number:
        return None
    try:
        return await asyncio.to_thread(_visible_number, principal, number)
    except (OSError, sqlite3.Error, RuntimeError):
        return None


async def _scan(store, scope, before):
    if before is None:
        return None
    try:
        return await duplicates.phone_snapshot(store, scope)
    except duplicates.IncompleteSnapshot:
        return None


async def preflight(store, scope, number, principal):
    """Keep mirror counts scoped and separate from private, unresolved website receipts."""
    before = await phone_guard.checkpoint(store)
    snapshot = await _scan(store, scope, before)
    website = await website_match(principal, number)
    result = {"matched": None}
    if snapshot is not None and before == await phone_guard.checkpoint(store):
        contacts, deals, pipelines, _ = snapshot
        key = duplicates.overlap_key(number)
        ids = sorted(deals.get(key, ()), reverse=True)
        result = {"matched": bool(contacts.get(key)), "open": len(ids), "lead_ids": ids,
                  "pipeline_ids": {i: pipelines[i] for i in ids if i in pipelines}}
    # An assignment can be revoked during the final mirror read.
    if website and snapshot is not None and scope is not None:
        if await website_match(principal, number) is not True:
            return {"matched": None}
    if website is False:
        return result
    if result["matched"] is None and website is None:
        return result
    if website is None and not result["matched"]:
        return {"matched": None}
    parts = []
    if result["matched"] is True:
        parts.append(f"Bu raqam CRMʼda bor. Ochiq bitimlar soni {result['open']}.")
    if website:
        result["website_match"] = True
        parts.append("Shu raqam bilan saytdan soʻrov kelgan. Mijozni alohida tekshiring.")
        if result["matched"] is None:
            parts.append("CRM kontaktlarini tekshirib boʻlmadi.")
        else:
            result["contact_match"] = result["matched"]
            result["matched"] = True
    else:
        parts.append("Sayt soʻrovlarini tekshirib boʻlmadi.")
    result["warning"] = " ".join(parts)
    return result


async def needs_confirmation(principal, owner, phone):
    """Apply the same access, coverage and website checks on direct submissions."""
    if not runtime.enabled():
        return await website_match(principal, phone) is not False
    scope = None if owner is None else (SELLER_FIELD_ID, owner)
    try:
        result = await preflight(await runtime.get_store(), scope, duplicates.digits(phone), principal)
        return result["matched"] is not False
    except ReadsBlocked:
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("Manual CRM check unavailable: %s", type(exc).__name__)
        return True


async def overlaps(store, scope):
    before = await phone_guard.checkpoint(store)
    snapshot = await _scan(store, scope, before)
    if snapshot is None or before != await phone_guard.checkpoint(store):
        return None
    contacts, deals, pipelines, common = snapshot
    shared = sum(len(ids) > 1 for ids in contacts.values())
    matches = sorted(((sorted(ids, reverse=True), number in common)
                      for number, ids in deals.items() if len(ids) > 1), reverse=True)
    groups = [ids for ids, _ in matches]
    labels = {i: pipelines[i] for group in groups for i in group if i in pipelines}
    return {"shared_numbers": shared, "groups": groups, "pipeline_ids": labels,
            "common_contact": [flag for _, flag in matches]}
