"""Proactive scanner: find missing phones across all open amoCRM deals and alert sellers."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

from src.services.core.crm.lead_owner_resolver import _tag_names
from src.services.core.crm.phone_hunter.alert_store import mark_phone_resolved, pending_alert_lead_ids
from src.services.core.crm.phone_hunter.amo_binder import (
    bind_phone_to_lead,
    collect_recent_dm_turns,
)
from src.services.core.crm.phone_hunter.context_extractor import (
    OWNER_SELF,
    _THIRD_PARTY_CUE_RE,
    extract_candidate_phones,
    format_e164_uz,
    scan_chat_history_for_phones,
)
from src.services.core.crm.phone_hunter.seller_notify import (
    has_populated_seller,
    notify_assigned_seller,
    notify_unassigned_missing_phone,
    resolve_deal_seller,
)
from src.services.core.crm.tg_amo_bridge.analyzer import CLOSED_STATUS_IDS, contact_phones
from src.time_utils import is_quiet_hours

logger = logging.getLogger("OishaPhoneScanner")

_ANON_CALL_MARKERS = ("номер не определен", "номер скрыт", "unknown caller")
_NOTE_TG_ID_RE = re.compile(r"(?:telegram\s*id|tg_id|tg\s*id)\s*[:=]\s*(\d{5,15})", re.IGNORECASE)
_NOTE_TG_USER_RE = re.compile(r"(?:user|username|telegram)\s*[:=]\s*@([a-zA-Z0-9_]{4,32})", re.IGNORECASE)
_REFERRAL_RE = re.compile(r"\b(?:tavsiya\w*|рекоменд\w*)", re.IGNORECASE)


@dataclass
class PhoneHuntSummary:
    checked_open_leads: int = 0
    missing_before: int = 0
    auto_recovered: int = 0
    seller_prompts_sent: int = 0
    general_prompts_sent: int = 0
    still_missing: int = 0
    recovered_leads: List[Tuple[int, str]] = field(default_factory=list)


def _clean_lead_person_name(lead_name: str) -> str:
    title = str(lead_name or "").strip()
    for prefix in ("DM Lead:", "Lid:", "Lead:"):
        if title.lower().startswith(prefix.lower()):
            title = title[len(prefix) :].strip()
    title = re.sub(r"\(\+?\d[\d\s\-()]{7,}\)", "", title).strip(" -|")
    return title or "Mijoz"


async def _fetch_all_open_leads(crm: Any, max_pages: int = 20) -> List[Dict[str, Any]]:
    leads: List[Dict[str, Any]] = []
    seen: set[int] = set()
    for page in range(1, max_pages + 1):
        batch = await crm.get_leads(limit=250, page=page, with_contacts=True, **{"order[created_at]": "desc"})
        if not batch:
            break
        for item in batch:
            lid = int(item.get("id") or 0)
            if lid > 0 and lid not in seen and int(item.get("status_id") or 0) not in CLOSED_STATUS_IDS:
                seen.add(lid)
                leads.append(item)
        if len(batch) < 250:
            break
    return leads


async def _read_contacts(crm: Any, params):
    # Retry this read only. Never repeat a write or continue with partial phone data.
    for attempt in range(3):
        resp = await asyncio.to_thread(
            requests.get,
            f"{crm.base_url}/api/v4/contacts",
            headers=crm._get_headers(),
            params=params,
            timeout=30,
        )
        if resp.status_code != 429 or attempt == 2:
            return resp
        retry = getattr(resp, "headers", {}).get("Retry-After", "").strip()
        if retry and (not retry.isascii() or not retry.isdigit() or len(retry) > 2 or int(retry) > 30):
            return resp
        await asyncio.sleep(max(2 ** (attempt + 1), int(retry or 0)))


async def _batch_fetch_contact_phones(crm: Any, cids: Sequence[int]) -> Dict[int, str]:
    """Fetch phones for hundreds of contact IDs in 200-ID batches (avoids N+1 HTTP calls)."""
    phone_by_cid: Dict[int, str] = {}
    if not cids:
        return phone_by_cid
    if not hasattr(crm, "base_url") or not hasattr(crm, "_get_headers"):
        for cid in cids:
            details = await crm.get_contact_details_async(int(cid)) if hasattr(crm, "get_contact_details_async") else None
            phones = contact_phones(details) if details else ()
            if phones:
                phone_by_cid[int(cid)] = f"+{phones[0]}"
        return phone_by_cid

    await asyncio.to_thread(crm._load_token)
    for start in range(0, len(cids), 200):
        chunk = cids[start : start + 200]
        params = [("limit", "250")] + [("filter[id][]", str(cid)) for cid in chunk]
        if start:
            await asyncio.sleep(0.35)
        resp = await _read_contacts(crm, params)
        if resp.status_code == 204:
            continue
        if resp.status_code != 200:
            # Skipping the batch would make every deal in it look phoneless.
            raise RuntimeError(f"amocrm_contacts_http_{resp.status_code}")
        for contact in (resp.json().get("_embedded") or {}).get("contacts") or []:
            cid = int(contact.get("id") or 0)
            phones = contact_phones(contact)
            if cid > 0 and phones:
                phone_by_cid[cid] = f"+{phones[0]}"
    return phone_by_cid


async def _extract_tg_identity(
    lead: Dict[str, Any], notes_texts: Sequence[str], db_pool: Any
) -> Tuple[Optional[int], str]:
    """Extract `(tg_user_id, username)` from tags, hunter_candidates, or lead notes."""
    tg_uid: Optional[int] = None
    username = ""
    for tag in _tag_names(lead):
        if tag.lower().startswith("tg:@") and len(tag) > 4:
            username = tag[4:].strip()
            break

    lid = int(lead.get("id") or 0)
    if db_pool is not None and lid > 0:
        try:
            rows = await db_pool.execute(
                "SELECT external_id FROM hunter_candidates WHERE lead_id=? AND external_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                [lid],
            )
            ext = str(rows[0]["external_id"] or "") if rows else ""
            if ext.startswith("tg:") and ext[3:].isdigit():
                tg_uid = int(ext[3:])
        except Exception:
            pass

    for body in notes_texts:
        if not tg_uid:
            m_id = _NOTE_TG_ID_RE.search(body)
            if m_id:
                tg_uid = int(m_id.group(1))
        if not username:
            m_u = _NOTE_TG_USER_RE.search(body)
            if m_u and m_u.group(1).lower() not in {"yoq", "none", "null"}:
                username = m_u.group(1)
    return tg_uid, username


async def _recover_from_telegram_sources(
    *,
    title: str,
    tg_uid: Optional[int],
    username: str,
    crm: Any,
    db: Any,
    user_client: Any,
    gemini_api_key: str,
) -> Tuple[str, str, Optional[int], str]:
    if db is not None and tg_uid and hasattr(db, "get_user"):
        ph = format_e164_uz(((await db.get_user(int(tg_uid))) or {}).get("phone"))
        if ph:
            return ph, "oisha_users_db", tg_uid, username

    if username and hasattr(crm, "find_contacts_by_query_async"):
        for c in await crm.find_contacts_by_query_async(username) or []:
            c_phones = contact_phones(c)
            ph = format_e164_uz(c_phones[0]) if c_phones else ""
            if ph:
                return ph, "amocrm_username_contact", tg_uid, username

    if user_client is not None and (tg_uid or username):
        try:
            entity = await user_client.get_entity(int(tg_uid) if tg_uid else username)
            tg_uid = int(getattr(entity, "id", 0) or 0) or tg_uid
            username = str(getattr(entity, "username", "") or username)
            ent_ph = format_e164_uz(getattr(entity, "phone", None))
            if ent_ph:
                return ent_ph, "telegram_profile", tg_uid, username
        except Exception:
            pass

    if tg_uid:
        person = _clean_lead_person_name(title)
        turns = await collect_recent_dm_turns(sender_id=tg_uid, sender_name=person, db=db, client=user_client, limit=35)
        found = await scan_chat_history_for_phones(turns, sender_id=tg_uid, sender_name=person, gemini_api_key=gemini_api_key)
        for item in reversed(found):
            if item.owner_kind == OWNER_SELF and item.phone:
                return item.phone, f"dm_history:{item.source}", tg_uid, username
    return "", "", tg_uid, username


def _client_phone_from_notes(note_texts: Sequence[str]) -> str:
    """Return the only phone in the notes, or empty when ambiguous or a third party's."""
    phones: set[str] = set()
    for text in note_texts:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        for idx, line in enumerate(lines):
            found = extract_candidate_phones(line)
            # The cue often sits on a neighbouring line ("Tavsiya qildi: Ali" / "Tel: ...").
            context = "\n".join(lines[max(0, idx - 2) : idx + 2])
            if found and (_THIRD_PARTY_CUE_RE.search(context) or _REFERRAL_RE.search(context)):
                return ""
            phones.update(found)
    return phones.pop() if len(phones) == 1 else ""


async def _try_recover_lead_phone(
    crm: Any,
    lead: Dict[str, Any],
    *,
    db: Any,
    db_pool: Any,
    user_client: Any,
    gemini_api_key: str,
) -> Tuple[str, str, Optional[int], str]:
    """Return `(phone, source, tg_uid, username)` if recoverable from title, notes, DB, or Telegram."""
    title = str(lead.get("name") or "")
    is_anon_call = any(m in title.lower() for m in _ANON_CALL_MARKERS)
    notes_raw = await crm.get_lead_notes(int(lead["id"])) if hasattr(crm, "get_lead_notes") else []
    note_texts = [
        str((n.get("params") or {}).get("text") or n.get("text") or "")
        for n in (notes_raw or [])[:15]
        if isinstance(n, dict)
    ]
    tg_uid, username = await _extract_tg_identity(lead, note_texts, db_pool)

    if not is_anon_call:
        title_phones = extract_candidate_phones(title)
        if title_phones:
            return title_phones[0], "lead_title", tg_uid, username
        note_phone = _client_phone_from_notes(note_texts)
        if note_phone:
            return note_phone, "lead_note", tg_uid, username

    return await _recover_from_telegram_sources(
        title=title, tg_uid=tg_uid, username=username, crm=crm,
        db=db, user_client=user_client, gemini_api_key=gemini_api_key,
    )


async def _partition_missing_leads(
    crm: Any, open_leads: Sequence[Dict[str, Any]], db_pool: Any
) -> List[Dict[str, Any]]:
    all_cids = sorted(
        {
            int(c["id"])
            for lead in open_leads
            for c in ((lead.get("_embedded") or {}).get("contacts") or [])
            if isinstance(c, dict) and c.get("id")
        }
    )
    phone_by_cid = await _batch_fetch_contact_phones(crm, all_cids)
    pending = await pending_alert_lead_ids(db_pool)
    missing: List[Dict[str, Any]] = []
    for lead in open_leads:
        c_refs = (lead.get("_embedded") or {}).get("contacts") or []
        if any(bool(phone_by_cid.get(int(c["id"]))) for c in c_refs if isinstance(c, dict) and c.get("id")):
            if int(lead["id"]) in pending:
                await mark_phone_resolved(db_pool, int(lead["id"]), "existing")
        else:
            missing.append(lead)
    return missing


async def _notify_missing_phone_lead(
    *,
    lead: Dict[str, Any],
    seller_key: Optional[str],
    username: str,
    summary: PhoneHuntSummary,
    bot_runtime: Any,
    crm: Any,
    db_pool: Any,
    max_seller_alerts_per_run: int,
    max_general_alerts_per_run: int,
) -> None:
    if seller_key and summary.seller_prompts_sent < max_seller_alerts_per_run:
        if await notify_assigned_seller(
            bot_runtime=bot_runtime, crm=crm, db_pool=db_pool,
            lead=lead, seller_key=seller_key, tg_username=username,
        ):
            summary.seller_prompts_sent += 1
    elif not seller_key and not has_populated_seller(lead) and summary.general_prompts_sent < max_general_alerts_per_run:
        if await notify_unassigned_missing_phone(
            bot_runtime=bot_runtime, crm=crm, db_pool=db_pool,
            lead=lead, tg_username=username,
        ):
            summary.general_prompts_sent += 1


async def scan_and_enrich_missing_phones(
    crm: Any,
    *,
    db: Any = None,
    db_pool: Any = None,
    user_client: Any = None,
    bot_runtime: Any = None,
    bridge_store: Any = None,
    gemini_api_key: str = "",
    max_pages: int = 20,
    max_seller_alerts_per_run: int = 10,
    max_general_alerts_per_run: int = 5,
) -> PhoneHuntSummary:
    """Scan all open amoCRM deals, auto-fill recoverable phones, and notify sellers or General topic."""
    summary = PhoneHuntSummary()
    if crm is None:
        return summary
    open_leads = await _fetch_all_open_leads(crm, max_pages=max_pages)
    summary.checked_open_leads = len(open_leads)
    if not open_leads:
        return summary

    missing_leads = await _partition_missing_leads(crm, open_leads, db_pool)
    summary.missing_before = len(missing_leads)
    quiet = is_quiet_hours()
    for lead in missing_leads:
        try:
            lid = int(lead["id"])
            phone, source, tg_uid, username = await _try_recover_lead_phone(
                crm, lead, db=db, db_pool=db_pool, user_client=user_client, gemini_api_key=gemini_api_key
            )
            if phone:
                res = await bind_phone_to_lead(
                    crm, lead_id=lid, phone=phone, person_name=_clean_lead_person_name(str(lead.get("name") or "")),
                    owner_kind=OWNER_SELF, source=f"scanner:{source}", sender_id=tg_uid,
                    username=username, db=db, db_pool=db_pool, bridge_store=bridge_store,
                )
                if res.ok:
                    summary.auto_recovered += 1
                    summary.recovered_leads.append((lid, res.phone))
                    await mark_phone_resolved(db_pool, lid, res.phone)
                    continue

            if not quiet:
                seller_key = await resolve_deal_seller(lead, db_pool=db_pool)
                await _notify_missing_phone_lead(
                    lead=lead, seller_key=seller_key, username=username, summary=summary,
                    bot_runtime=bot_runtime, crm=crm, db_pool=db_pool,
                    max_seller_alerts_per_run=max_seller_alerts_per_run,
                    max_general_alerts_per_run=max_general_alerts_per_run,
                )
        except Exception as exc:
            logger.warning("[PHONE-HUNTER] lead=%s oʻtkazib yuborildi: %s", lead.get("id"), type(exc).__name__)
    summary.still_missing = summary.missing_before - summary.auto_recovered
    return summary


__all__ = ["PhoneHuntSummary", "is_quiet_hours", "resolve_deal_seller", "scan_and_enrich_missing_phones"]
