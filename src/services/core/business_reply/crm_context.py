"""AmoCRM kontakt, bitim, ochiq vazifalar va izohlarni mijoz konteksti uchun yuklash."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)
_HANDLE_RE = re.compile(r"(?:(?:https?://)?(?:www\.)?t(?:elegram)?\.me/)?@?([A-Za-z0-9_]{5,32})/?")


def _extract_handles(contact: Dict[str, Any]) -> List[str]:
    handles: List[str] = []
    for cf in contact.get("custom_fields_values") or []:
        for item in (cf.get("values") or []) if isinstance(cf, dict) else []:
            if not isinstance(item, dict):
                continue
            match = _HANDLE_RE.fullmatch(str(item.get("value") or "").strip())
            if match:
                handles.append(match.group(1).lower())
    return handles


def mentions_username(contact: Dict[str, Any], username: str) -> bool:
    """Kontaktning maydon qiymatlaridan biri aynan shu Telegram username boʻlsa."""
    target = username.lower().lstrip("@")
    return bool(target) and target in _extract_handles(contact)


def _has_conflicting_username(contact: Dict[str, Any], username: str) -> bool:
    target = username.lower().lstrip("@")
    if not target:
        return False
    handles = _extract_handles(contact)
    return bool(handles) and target not in handles


def _digits(phone: str) -> str:
    return re.sub(r"\D+", "", str(phone or ""))


def _fmt_time(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        value = datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, datetime):
        from src.time_utils import get_local_now

        return value.astimezone(get_local_now().tzinfo).strftime("%d.%m %H:%M")
    return ""


async def find_contacts(
    amo: Any,
    phone: str,
    username: str,
    linked_cid: Optional[int],
    *,
    allow_phone_lookup: bool = True,
) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    seen: set[int] = set()
    if linked_cid and hasattr(amo, "get_contact_details_async"):
        detail = await amo.get_contact_details_async(int(linked_cid))
        if isinstance(detail, dict) and detail.get("id"):
            seen.add(int(detail["id"]))
            found.append(detail)
    if not found and allow_phone_lookup and phone and hasattr(amo, "find_contacts_by_phone_async"):
        raw = [c for c in (await amo.find_contacts_by_phone_async(phone) or []) if isinstance(c, dict)]
        matched = [c for c in raw if not _has_conflicting_username(c, username)]
        if username:
            exact = [c for c in matched if mentions_username(c, username)]
            matched = exact or matched
        if len(matched) > 1 and not username:
            matched = matched[:1]
        for c in matched:
            cid = int(c.get("id") or 0)
            if cid and cid not in seen:
                seen.add(cid)
                found.append(c)
    if not found and len(username) >= 5 and hasattr(amo, "find_contacts_by_query_async"):
        for c in await amo.find_contacts_by_query_async(username) or []:
            if not isinstance(c, dict):
                continue
            cid = int(c.get("id") or 0)
            if cid and cid not in seen and mentions_username(c, username):
                seen.add(cid)
                found.append(c)
    return found


def note_lines(notes: List[Dict[str, Any]]) -> List[str]:
    rows: List[str] = []
    for note in notes[:10]:
        params = note.get("params") or {}
        kind = str(note.get("note_type") or "")
        when = _fmt_time(int(note.get("created_at") or 0)) if note.get("created_at") else ""
        if kind in ("call_in", "call_out", "10", "11"):
            direction = "kiruvchi" if kind in ("call_in", "10") else "chiquvchi"
            rows.append(f"[{when}] qoʻngʻiroq {direction}, {params.get('duration', 0)} s")
        elif params.get("text"):
            rows.append(f"[{when}] izoh: {str(params['text'])[:450]}")
    return rows


def extract_contact_phone(amo: Any, contact: Dict[str, Any]) -> str:
    fn = getattr(amo, "_phone_from_contact", None)
    if callable(fn):
        return _digits(fn(contact))
    for fld in contact.get("custom_fields_values") or []:
        if not isinstance(fld, dict) or str(fld.get("field_code") or "").upper() != "PHONE":
            continue
        for item in fld.get("values") or []:
            if isinstance(item, dict) and item.get("value"):
                return _digits(item["value"])
    return ""


async def _load_single_lead(
    amo: Any, lead_id: int, ctx: Any
) -> Tuple[List[str], List[Dict[str, Any]]]:
    lead = await amo.get_lead(lead_id) or {}
    if not ctx.phone and hasattr(amo, "get_primary_contact_phone"):
        ctx.phone = _digits(await amo.get_primary_contact_phone(lead))
    status_id = int(lead.get("status_id") or 0)
    status = {142: "yopilgan: sotildi", 143: "yopilgan: yoʻqotilgan"}.get(status_id, "ochiq")
    rows = [f"Bitim #{lead_id}: {lead.get('name', '')}, summa {lead.get('price') or 0}, holat {status}"]
    custom_fields = lead.get("custom_fields_values")
    for cf in custom_fields[:5] if isinstance(custom_fields, list) else []:
        if not isinstance(cf, dict):
            continue
        fname = cf.get("field_name") or cf.get("field_code")
        vals = [str(v.get("value", "")) for v in (cf.get("values") or []) if isinstance(v, dict) and v.get("value")]
        if fname and vals:
            rows.append(f"  {fname}: {', '.join(vals)[:200]}")
    if status_id not in (142, 143) and hasattr(amo, "get_lead_open_tasks"):
        for task in (await amo.get_lead_open_tasks(lead_id) or [])[:3]:
            if isinstance(task, dict) and task.get("text"):
                rows.append(f"  ochiq vazifa: {str(task['text'])[:220]}")
    l_notes = await amo.get_lead_notes(lead_id) or []
    rows.extend(note_lines(l_notes))
    return rows, l_notes


def _ordered_lead_ids(contacts: List[Dict[str, Any]], linked_lid: Optional[int]) -> List[int]:
    lead_set = {
        int(lead["id"])
        for c in contacts
        for lead in ((c.get("_embedded") or {}).get("leads") or [])
        if isinstance(lead, dict) and lead.get("id")
    }
    ordered: List[int] = []
    if linked_lid and int(linked_lid) > 0:
        ordered.append(int(linked_lid))
        lead_set.discard(int(linked_lid))
    ordered.extend(sorted(lead_set, reverse=True))
    return ordered[:3]


def _is_generic_contact_name(name: str) -> bool:
    low = re.sub(r"[^a-zа-яёўқғҳ0-9\s]+", " ", str(name or "").lower()).strip()
    if not low or low.replace(" ", "").isdigit():
        return True
    return any(low.startswith(p) for p in ("call ", "входящий", "исходящий", "mijoz", "client", "lead", "telegram"))


def _name_overlaps(client_name: str, crm_name: str) -> bool:
    if not client_name or _is_generic_contact_name(crm_name):
        return True
    c_tokens = {t[:4] for t in re.findall(r"\w{3,}", client_name.lower())}
    r_tokens = {t[:4] for t in re.findall(r"\w{3,}", crm_name.lower())}
    return bool(c_tokens & r_tokens) if (c_tokens and r_tokens) else True


def _allow_history_phone_contact(
    contact: Dict[str, Any], ctx: Any, self_claimed: bool
) -> bool:
    if _has_conflicting_username(contact, ctx.username):
        return False
    crm_name = str(contact.get("name") or "")
    if not _name_overlaps(ctx.name, crm_name):
        return False
    if not ctx.name or _is_generic_contact_name(crm_name):
        return self_claimed
    return True


async def load_crm_for_context(
    amo: Any,
    ctx: Any,
    linked_cid: Optional[int] = None,
    linked_lid: Optional[int] = None,
    history_phone: str = "",
    history_phone_self_claimed: bool = False,
) -> Tuple[List[int], List[Dict[str, Any]]]:
    """AmoCRM kontakt, bitim va barcha (bitim + kontakt) izohlarini yuklash."""
    if amo is None:
        return [], []
    contacts = await find_contacts(amo, ctx.phone, ctx.username, linked_cid)
    if not contacts and history_phone and not ctx.phone:
        from src.services.core.business_reply import filters

        if not filters.is_staff_phone(history_phone):
            candidates = await find_contacts(amo, history_phone, ctx.username, None)
            contacts = [
                c for c in candidates if _allow_history_phone_contact(c, ctx, history_phone_self_claimed)
            ]
            if contacts:
                ctx.phone = history_phone
    for c in contacts:
        if not ctx.phone:
            ctx.phone = extract_contact_phone(amo, c)
    lead_ids = _ordered_lead_ids(contacts, linked_lid)
    rows = [f"Kontakt: {c.get('name', '')}" for c in contacts[:3] if c.get("name")]
    all_notes: Dict[Any, Dict[str, Any]] = {}

    for lead_id in lead_ids:
        l_rows, l_notes = await _load_single_lead(amo, lead_id, ctx)
        rows.extend(l_rows)
        for n in l_notes:
            if isinstance(n, dict):
                all_notes[n.get("id") or id(n)] = {**n, "_source_lead_id": lead_id}

    if hasattr(amo, "get_notes"):
        for c in contacts[:2]:
            cid = int(c.get("id") or 0)
            if cid:
                for n in await amo.get_notes("contacts", entity_id=cid, limit=25) or []:
                    if isinstance(n, dict):
                        all_notes[n.get("id") or id(n)] = {**n, "_source_lead_id": 0}

    ctx.crm = rows
    return lead_ids, list(all_notes.values())
