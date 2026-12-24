"""Bind resolved phone numbers into amoCRM deal Contact PHONE fields."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from src.services.core.crm.phone_hunter.context_extractor import (
    OWNER_DEAL_CONTACT,
    OWNER_IGNORE,
    OWNER_OTHER_CARD,
    OWNER_SELF,
    PhoneOwnership,
    format_e164_uz,
)
from src.services.core.crm.tg_amo_bridge.analyzer import CLOSED_STATUS_IDS

logger = logging.getLogger("OishaPhoneBinder")


@dataclass(frozen=True)
class BindResult:
    ok: bool
    action: str  # "added_to_contact" | "created_and_linked" | "linked_existing" | "already_present" | "skipped"
    lead_id: Optional[int] = None
    contact_id: Optional[int] = None
    phone: str = ""
    reason: str = ""


def _lead_primary_cid(lead: Optional[Dict[str, Any]]) -> Optional[int]:
    if not isinstance(lead, dict):
        return None
    contacts = (lead.get("_embedded") or {}).get("contacts") or lead.get("contacts") or []
    for item in contacts:
        cid = int(item.get("id") or 0) if isinstance(item, dict) else 0
        if cid > 0:
            return cid
    return None


def _lead_matches_tg(lead: Dict[str, Any], sender_id: Optional[int], username: Optional[str]) -> bool:
    uname = (username or "").lstrip("@").strip().lower()
    tags = [str(t.get("name") or "").lower() for t in ((lead.get("_embedded") or {}).get("tags") or []) if isinstance(t, dict)]
    if uname and f"tg:@{uname}" in tags:
        return True
    name_low = str(lead.get("name") or "").lower()
    if uname and f"@{uname}" in name_low:
        return True
    if sender_id and str(sender_id) in name_low:
        return True
    return False


async def _fetch_lead_with_contacts(crm: Any, lead_id: int) -> Optional[Dict[str, Any]]:
    if hasattr(crm, "_authed_request") and hasattr(crm, "base_url"):
        import requests

        resp = await crm._authed_request(
            requests.get,
            f"{crm.base_url}/api/v4/leads/{int(lead_id)}",
            params={"with": "contacts"},
            timeout=25,
        )
        if resp is not None and resp.status_code == 200:
            return resp.json()
    if hasattr(crm, "get_lead"):
        return await crm.get_lead(int(lead_id))
    return None


async def _lookup_hunter_lead(db_pool: Any, sender_id: Optional[int], username: Optional[str]) -> Optional[int]:
    if db_pool is None:
        return None
    keys: List[str] = []
    if sender_id:
        keys.append(f"ext:tg:{int(sender_id)}")
    uname = (username or "").lstrip("@").strip().lower()
    if uname and len(uname) >= 4:
        keys.append(f"user:{uname}")
    for key in keys:
        try:
            rows = await db_pool.execute(
                "SELECT lead_id FROM hunter_keys WHERE key=? AND lead_id IS NOT NULL",
                [key],
            )
            if rows and rows[0].get("lead_id"):
                return int(rows[0]["lead_id"])
        except Exception as exc:
            logger.debug("[PHONE-BIND] hunter_keys lookup skipped: %s", type(exc).__name__)
    return None


async def find_sender_open_deal(
    crm: Any,
    *,
    sender_id: Optional[int],
    username: Optional[str] = None,
    sender_name: str = "",
    db_pool: Any = None,
    bridge_store: Any = None,
) -> Tuple[Optional[int], Optional[int], Optional[Dict[str, Any]]]:
    """Locate the open amoCRM deal and primary contact for a Telegram interlocutor."""
    candidate_ids: List[int] = []
    hunter_lid = await _lookup_hunter_lead(db_pool, sender_id, username)
    if hunter_lid:
        candidate_ids.append(hunter_lid)

    if bridge_store and sender_id and hasattr(bridge_store, "get_chat_link"):
        cached = await bridge_store.get_chat_link(int(sender_id))
        if cached and cached.get("linked_lead_id"):
            lid = int(cached["linked_lead_id"])
            if lid not in candidate_ids:
                candidate_ids.append(lid)

    for lid in candidate_ids:
        lead = await _fetch_lead_with_contacts(crm, lid)
        if lead and int(lead.get("status_id") or 0) not in CLOSED_STATUS_IDS:
            return lid, _lead_primary_cid(lead), lead

    uname = (username or "").lstrip("@").strip()
    if uname and hasattr(crm, "search_leads"):
        for query in (f"tg:@{uname}", uname):
            for item in await crm.search_leads(query, limit=5) or []:
                if int(item.get("status_id") or 0) in CLOSED_STATUS_IDS:
                    continue
                if _lead_matches_tg(item, sender_id, uname):
                    lid = int(item["id"])
                    return lid, _lead_primary_cid(item), item

    if sender_name and hasattr(crm, "search_leads"):
        dm_title = f"DM Lead: {sender_name.strip()}"
        matches = [
            it for it in (await crm.search_leads(dm_title, limit=5) or [])
            if int(it.get("status_id") or 0) not in CLOSED_STATUS_IDS
            and str(it.get("name") or "").strip().lower() == dm_title.lower()
        ]
        if len(matches) == 1:
            lid = int(matches[0]["id"])
            return lid, _lead_primary_cid(matches[0]), matches[0]

    return None, None, None


async def find_target_card_by_hint(
    crm: Any, *, target_hint: str, person_name: str
) -> Tuple[Optional[int], Optional[int], Optional[Dict[str, Any]]]:
    """Require the explicit target and the person's name to identify the same open card."""
    from . import secondary_binding as secondary

    try:
        lead = await secondary.target(crm, target_hint, person_name)
        return lead["id"], secondary.guard.primary(lead, lead["id"]), lead
    except Exception as exc:
        logger.debug("[PHONE-BIND] target not verified: %s", type(exc).__name__)
        return None, None, None


async def _bind_secondary(crm, item, pool, bridge, sender_id, username, expected=None):
    from . import secondary_binding as secondary

    phone = format_e164_uz(item.phone)
    if not phone or crm is None:
        return BindResult(False, "skipped", reason="invalid_phone_or_lead")
    name = item.person_name.strip()
    display = f"{name} ({item.role_note})" if item.role_note else name
    try:
        lid, cid, action = await secondary.bind(
            crm, pool, bridge, sender_id, username, item, phone, display, expected,
        )
    except secondary.claims.LeaseLost:
        return BindResult(False, "skipped", reason="phone_binding_busy")
    except secondary.claims.UnconfirmedWrite:
        return BindResult(False, "skipped", reason="phone_write_unconfirmed")
    except Exception as exc:
        logger.warning("[PHONE-BIND] secondary contact held: %s", type(exc).__name__)
        return BindResult(False, "skipped", reason="phone_binding_review")
    if action != "already_present":
        try:
            await _write_bind_note_and_title(
                crm, lead_id=lid, lead_title="", formatted=phone, owner_kind=item.owner_kind,
                clean_name=name, display_name=display, source=item.source,
            )
        except Exception as exc:
            logger.warning("[PHONE-BIND] optional secondary note skipped: %s", type(exc).__name__)
    return BindResult(True, action, lead_id=lid, contact_id=cid, phone=phone)


async def _persist_self_links(
    *,
    lead_id: int,
    contact_id: int,
    formatted: str,
    sender_id: Optional[int],
    username: Optional[str],
    db: Any,
    db_pool: Any,
    bridge_store: Any,
    held=None,
) -> None:
    if db_pool is not None:
        if held is None:
            return
        await held.record(lead_id)
    if db is not None and sender_id and hasattr(db, "upsert_user"):
        try:
            await db.upsert_user(int(sender_id), phone=formatted)
        except Exception as exc:
            logger.debug("[PHONE-BIND] db.upsert_user skipped: %s", type(exc).__name__)
    if bridge_store is not None and sender_id and hasattr(bridge_store, "upsert_chat_link"):
        try:
            await bridge_store.upsert_chat_link(
                int(sender_id),
                phone=formatted.lstrip("+"),
                username=username,
                linked_contact_id=int(contact_id),
                linked_lead_id=int(lead_id),
            )
        except Exception as exc:
            logger.debug("[PHONE-BIND] bridge_store update skipped: %s", type(exc).__name__)


async def _write_bind_note_and_title(
    crm: Any,
    *,
    lead_id: int,
    lead_title: str,
    formatted: str,
    owner_kind: str,
    clean_name: str,
    display_name: str,
    source: str,
) -> None:
    if owner_kind == OWNER_SELF and lead_title.startswith("DM Lead:") and formatted not in lead_title and hasattr(crm, "patch_lead"):
        await crm.patch_lead(int(lead_id), {"name": f"{lead_title} ({formatted})"})
    owner_desc = display_name if owner_kind != OWNER_SELF else f"{clean_name} (mijozning oʻzi)"
    note = (
        f"📞 [Oisha Auto-Phone] Telefon raqami kontakt kartochkasiga avtomatik kiritildi: {formatted}\n"
        f"• Kimniki: {owner_desc}\n"
        f"• Manba: {source}"
    )
    if hasattr(crm, "add_lead_note"):
        note_fn = crm.add_lead_note
        await (note_fn(int(lead_id), note) if asyncio.iscoroutinefunction(note_fn) else asyncio.to_thread(note_fn, int(lead_id), note))


async def _bind_self(crm, lead_id, phone, name, source, sender_id, username, db, db_pool, bridge_store):
    from . import self_binding as guard

    started = False
    try:
        async with guard.reserve(crm, db_pool, bridge_store, lead_id, phone, sender_id, username) as held:
            lead = await _fetch_lead_with_contacts(crm, lead_id)
            cid = guard.primary(lead, lead_id)
            present = await guard.contact_status(crm, lead_id, cid, phone)
            if held is not None:
                await held.arm()
            started = True
            action = "already_present"
            if not present:
                cid, action = await guard.attach(crm, lead_id, cid, name, phone)
                fresh = await _fetch_lead_with_contacts(crm, lead_id)
                if guard.primary(fresh, lead_id) != cid:
                    raise guard.claims.UnconfirmedWrite
            await _persist_self_links(
                lead_id=lead_id, contact_id=cid, formatted=phone, sender_id=sender_id,
                username=username, db=db, db_pool=db_pool, bridge_store=bridge_store, held=held,
            )
        if not present:
            try:
                await _write_bind_note_and_title(
                    crm, lead_id=lead_id, lead_title=str(lead.get("name") or "").strip(),
                    formatted=phone, owner_kind=OWNER_SELF, clean_name=name, display_name=name,
                    source=source,
                )
            except Exception as exc:
                logger.warning("[PHONE-BIND] optional enrichment skipped: %s", type(exc).__name__)
        return BindResult(True, action, lead_id=lead_id, contact_id=cid, phone=phone)
    except guard.claims.LeaseLost:
        reason = "phone_binding_busy"
    except guard.claims.UnconfirmedWrite:
        reason = "phone_write_unconfirmed"
    except Exception as exc:
        logger.warning("[PHONE-BIND] self-link held: %s", type(exc).__name__)
        reason = "phone_write_unconfirmed" if started else "phone_binding_review"
    return BindResult(False, "skipped", reason=reason)


async def bind_phone_to_lead(
    crm: Any,
    *,
    lead_id: int,
    phone: str,
    person_name: str,
    owner_kind: str = OWNER_SELF,
    role_note: str = "",
    source: str = "chat_context",
    sender_id: Optional[int] = None,
    username: Optional[str] = None,
    db: Any = None,
    db_pool: Any = None,
    bridge_store: Any = None,
) -> BindResult:
    """Attach `phone` into the Contact PHONE section of `lead_id` in amoCRM."""
    formatted = format_e164_uz(phone)
    if not formatted or crm is None or int(lead_id or 0) <= 0:
        return BindResult(False, "skipped", lead_id=lead_id, reason="invalid_phone_or_lead")

    clean_name = (person_name or "").strip() or "Mijoz"
    if owner_kind == OWNER_SELF:
        return await _bind_self(
            crm, int(lead_id), formatted, clean_name, source, sender_id, username, db, db_pool, bridge_store,
        )

    item = PhoneOwnership(formatted, owner_kind, clean_name, role_note=role_note, source=source)
    return await _bind_secondary(crm, item, db_pool, bridge_store, sender_id, username, expected=lead_id)


async def apply_ownership_to_amocrm(
    crm: Any,
    ownership: PhoneOwnership,
    *,
    sender_id: Optional[int],
    username: Optional[str],
    sender_name: str,
    db: Any = None,
    db_pool: Any = None,
    bridge_store: Any = None,
) -> BindResult:
    """Route a classified `PhoneOwnership` to the right amoCRM card."""
    if ownership.owner_kind == OWNER_IGNORE:
        return BindResult(False, "skipped", reason="ignored_by_context")

    if ownership.owner_kind in (OWNER_DEAL_CONTACT, OWNER_OTHER_CARD):
        return await _bind_secondary(crm, ownership, db_pool, bridge_store, sender_id, username)
    if ownership.owner_kind != OWNER_SELF:
        return BindResult(False, "skipped", reason="phone_binding_review")

    lead_id, _, _ = await find_sender_open_deal(
        crm, sender_id=sender_id, username=username, sender_name=sender_name,
        db_pool=db_pool, bridge_store=bridge_store,
    )
    if not lead_id:
        return BindResult(False, "skipped", reason="no_open_deal_found")

    return await bind_phone_to_lead(
        crm, lead_id=lead_id, phone=ownership.phone, person_name=ownership.person_name,
        owner_kind=OWNER_SELF, role_note=ownership.role_note, source=ownership.source,
        sender_id=sender_id, username=username, db=db, db_pool=db_pool, bridge_store=bridge_store,
    )


from src.services.core.crm.phone_hunter.turn_loader import collect_recent_dm_turns  # noqa: E402,F401
