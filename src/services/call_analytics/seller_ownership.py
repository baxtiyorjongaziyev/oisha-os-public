"""15 kunlik lid egaligi qoidasi ("Sotuvchi" maydoni, amoCRM 1559389).

Qoida (egasi, 2026-12-09): lid bilan 15 kun hech kim gaplashmagan boʻlsa, 16-kuni kim
gaplashsa, lid (va sotuv) oʻsha sotuvchiga yoziladi.
Boʻsh lidga birinchi ulangan suhbat egasi yoziladi. Javobsiz urinish yetarli emas.

Soatlik "Sotuv nazorati" har ishga tushganda:
1. Oxirgi oraliqdagi javob berilgan Moizvonki qoʻngʻiroqlarini oladi. Har raqam uchun amoCRMdan
   Sotuv voronkasidagi bitta ochiq lidni topadi (bir nechta boʻlsa tegmaydi).
2. Maydon boʻsh boʻlsa, qoʻngʻiroq qilgan sotuvchi yoziladi. Maydonda boshqa sotuvchi boʻlsa,
   qoʻngʻiroqdan oldingi 15 kun ichida aloqa (qoʻngʻiroq yoki xabar) yoki lid yaratilgani
   tekshiriladi: 15 kun jim boʻlgan boʻlsa maydon qoʻngʻiroq qilgan sotuvchiga oʻtadi, aks holda
   oʻzgarmaydi va hisobotda koʻrsatiladi.
3. Kimdir maydonni qoʻlda bir sotuvchidan boshqasiga oʻzgartirgan boʻlsa va undan oldingi 15
   kunda aloqa boʻlgan boʻlsa, hisobotda ogohlantirish chiqadi.

``SELLER_OWNERSHIP_MODE``: ``live`` (standart, egasi tasdiqlagan) maydonni oʻzgartiradi,
``report`` faqat hisobotda koʻrsatadi, ``off`` oʻchiradi. amoCRM tokeni faqat oʻqiladi
(``read_access_token``), refresh qilinmaydi va faylga yozilmaydi.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.private_identity import real_text
from src.services.call_analytics.contact_evidence import linked_calls, scheduled_callbacks
from src.services.call_analytics.sales_control import (
    BOT_USER_ID, PIPELINE_ID, SELLER_FIELD_ID, UNASSIGNED, _answered, _base_url, _get_paged, _int,
    amo_session, is_real_lead, norm_phone, read_access_token, seller_slug,
)

logger = logging.getLogger(__name__)

OWNERSHIP_DAYS = 15
DAY = 86400
CLOSED_STATUSES = (142, 143)
# Live amoCRM enum IDs, "Sotuvchi" maydoni (phone_hunter/seller_notify.py bilan bir xil, 2026-12-03).
SELLER_ENUMS: Dict[str, int] = {real_text("sigmona"): 1390507, real_text("tetamura"): 1390509, real_text("omeganzerin"): 1390511}
ENUM_SLUGS = {v: k for k, v in SELLER_ENUMS.items()}
CONTACT_TYPES = ("outgoing_call", "incoming_call", "outgoing_chat_message")
CHANGE_EVENT = f"custom_field_{SELLER_FIELD_ID}_value_changed"
NOTE_PREFIX = "Oisha: 15 kun qoidasi"
OWN_CALL_GAP = 180  # sek: sotuvchining oʻz qoʻngʻiroq eventi shu oraliqda deb hisoblanadi


def ownership_mode() -> str:
    mode = (os.environ.get("SELLER_OWNERSHIP_MODE") or "live").strip().lower()
    return mode if mode in {"off", "report", "live"} else "report"


@dataclass
class OwnershipItem:
    kind: str  # assigned | reassigned | kept | early_change
    lead_id: int
    lead_name: str
    seller: str  # qoʻngʻiroq qilgan (yoki qoʻlda yozilgan) sotuvchi
    previous: str  # oldingi "Sotuvchi" qiymati (slug yoki UNASSIGNED)
    days: Optional[int] = None  # oxirgi aloqadan beri toʻliq kunlar (kept / early_change)
    applied: bool = False
    failed: bool = False
    answered: bool = True  # False: sotuvchi qoʻngʻiroq qildi, mijoz koʻtarmadi


# --- Sof hisoblar -----------------------------------------------------------------------------

def _is_contact(ev: Dict[str, Any]) -> bool:
    """Qoʻngʻiroq (kiruvchi/chiquvchi) yoki odam yozgan xabar. Tizim va bot xabari aloqa emas."""
    kind = ev.get("type")
    if kind in ("outgoing_call", "incoming_call"):
        return True
    return kind == "outgoing_chat_message" and _int(ev.get("created_by")) not in (0, BOT_USER_ID)


def last_contact_ts(events: Iterable[Dict[str, Any]], created_at: int, before_ts: int, skip_ts: Iterable[int] = ()) -> int:
    """``before_ts`` gacha oxirgi aloqa vaqti; aloqa boʻlmasa lid yaratilgan vaqt.

    ``skip_ts`` - yangi sotuvchining oʻz qoʻngʻiroqlari (ular "boshqa odam aloqasi" emas).
    """
    skip = list(skip_ts)
    times = [_int(created_at)]
    for ev in events:
        ts = _int(ev.get("created_at"))
        own_call = ev.get("type") != "outgoing_chat_message" and any(abs(ts - s) <= OWN_CALL_GAP for s in skip)
        if ts and ts < before_ts and _is_contact(ev) and not own_call:
            times.append(ts)
    return max(times)


def hour_conversations(
    calls: Iterable[Dict[str, Any]], account_slugs: Dict[str, str], start_ts: int, end_ts: int,
    *, connected_only: bool = False,
) -> Dict[str, Tuple[str, int]]:
    """Oraliqda gaplashilgan raqamlar: ``{raqam: (sotuvchi, bugungi birinchi qoʻngʻiroq vaqti)}``.

    Birinchi ulangan suhbat egasi olinadi. Vaqt teng boʻlsa, taxmin qilinmaydi.
    """
    first: Dict[Tuple[str, str], int] = {}
    spoke: Dict[str, Tuple[int, set]] = {}
    from src.services.call_analytics.hourly_roster import find_staff

    owner_phone = norm_phone(find_staff("baxtiyorjon").phone)
    for c in calls:
        slug = account_slugs.get(str(c.get("user_account") or "").lower())
        phone = norm_phone(c.get("client_number"))
        ts = _int(c.get("start_time"))
        if slug not in SELLER_ENUMS or len(phone) < 9 or not ts or norm_phone(c.get("src_number")) == owner_phone:
            continue
        key = (phone, slug)
        first[key] = min(first.get(key, ts), ts)
        if _answered(c) and _int(c.get("duration")) > 0 and start_ts <= ts < end_ts:
            if phone not in spoke or ts < spoke[phone][0]:
                spoke[phone] = (ts, set())
            if ts == spoke[phone][0]:
                spoke[phone][1].add(slug)
    return {phone: (slug, ts if connected_only else first[(phone, slug)]) for phone, (ts, sellers) in spoke.items()
            if len(sellers) == 1 for slug in sellers}


def decide(lead: Dict[str, Any], caller: str, last_ts: int, ref_ts: int) -> Optional[OwnershipItem]:
    current = seller_slug(lead)
    if current == caller:
        return None
    lid = _int(lead.get("id"))
    name = str(lead.get("name") or f"#{lid}")
    if current == UNASSIGNED:
        return OwnershipItem("assigned", lid, name, caller, current)
    days = max(0, (ref_ts - last_ts) // DAY)
    if days >= OWNERSHIP_DAYS:
        # Eventlar faqat 15 kunlik oynada oʻqiladi: aniq kun emas, "15 kundan ortiq".
        return OwnershipItem("reassigned", lid, name, caller, current)
    return OwnershipItem("kept", lid, name, caller, current, days=days)


def _changed_slug(values: Any) -> str:
    for item in values or []:
        v = (item or {}).get("custom_field_value") or {}
        enum = _int(v.get("enum_id"))
        if enum in ENUM_SLUGS:
            return ENUM_SLUGS[enum]
        text = str(v.get("text") or v.get("value") or "").strip().lower()
        if text:
            return real_text("sigmona") if text == real_text("sigmon") else text
    return UNASSIGNED


def _phones(contact: Dict[str, Any]) -> List[str]:
    out = []
    for f in contact.get("custom_fields_values") or []:
        if str(f.get("field_code") or "").upper() == "PHONE":
            out += [norm_phone(v.get("value")) for v in f.get("values") or []]
    return [p for p in out if len(p) >= 9]


def _is_open_sales_lead(lead: Dict[str, Any]) -> bool:
    return (
        is_real_lead(lead)
        and _int(lead.get("pipeline_id")) == PIPELINE_ID
        and _int(lead.get("status_id")) not in CLOSED_STATUSES
    )


# --- amoCRM ---------------------------------------------------------------------------------

def _leads_by_ids(session: Any, base: str, ids: Iterable[int]) -> List[Dict[str, Any]]:
    ids = sorted(set(ids))
    out: List[Dict[str, Any]] = []
    for i in range(0, len(ids), 50):
        out += _get_paged(session, base, "/api/v4/leads", [
            ("limit", 250), ("with", "contacts"), *[("filter[id][]", x) for x in ids[i:i + 50]],
        ], "leads", max_pages=2, strict=True)
    return out


def contact_blocked(contact):
    from src.services.core.crm.non_client_filter import is_text_marked_as_non_client
    from src.services.core.crm.privacy_exclusions import is_private_contact

    names = [contact.get("name") or "", *[t["name"] for t in contact["_embedded"].get("tags", [])]]
    return is_private_contact(contact_id=contact["id"]) or is_text_marked_as_non_client(" ".join(names))[0]


def tag_seller(name):
    from src.handlers.group_lead_crm import _SELLER_PREFIX_RE
    from src.services.core.daily_priority.ownership import SELLER_ALIASES

    raw = _SELLER_PREFIX_RE.sub("", name.strip()).lower().strip()
    return next((key for key, aliases in SELLER_ALIASES.items() if raw in aliases), raw)


def open_leads_by_phone(session: Any, base: str, phone: str) -> List[Dict[str, Any]]:
    contacts = _get_paged(session, base, "/api/v4/contacts", [("query", phone), ("with", "leads"), ("limit", 50)], "contacts", max_pages=2, strict=True)
    lead_ids = set()
    for c in contacts:
        if phone not in _phones(c):
            continue
        if contact_blocked(c):
            return []
        lead_ids |= {_int(ld.get("id")) for ld in (c.get("_embedded") or {}).get("leads") or []}
    lead_ids.discard(0)
    return [ld for ld in _leads_by_ids(session, base, lead_ids) if _is_open_sales_lead(ld)] if lead_ids else []


def lead_contact_events(session: Any, base: str, lead_id: int, from_ts: int, to_ts: int) -> List[Dict[str, Any]]:
    return _get_paged(session, base, "/api/v4/events", [
        ("limit", 100), ("filter[entity]", "lead"), ("filter[entity_id][]", lead_id),
        ("filter[created_at][from]", from_ts), ("filter[created_at][to]", to_ts),
        *[(f"filter[type][{i}]", t) for i, t in enumerate(CONTACT_TYPES)],
    ], "events", max_pages=10, strict=True)


def _prior_activity(
    session: Any, base: str, lead: dict, at: int, gap: int = 0, skip: Iterable[int] = (), attempts: Iterable[int] = (),
) -> int:
    """Use the same call evidence as the daily warning, excluding the new caller."""
    lid = _int(lead["id"])
    since = at - OWNERSHIP_DAYS * DAY
    events = lead_contact_events(session, base, lid, since, at - 1)
    prior = (e for e in events if e.get("type") == "outgoing_chat_message" or _int(e.get("created_at")) < at - gap)
    # Only an outgoing event can be explained by a missed outgoing attempt.
    prior = (e for e in prior if e.get("type") != "outgoing_call" or
             not any(abs(_int(e["created_at"]) - t) <= OWN_CALL_GAP for t in attempts))
    last = last_contact_ts(prior, _int(lead.get("created_at")), at, skip)
    if at - last < OWNERSHIP_DAYS * DAY:
        return last
    times = linked_calls(session, base, [lead], since, at - gap, scoped=True)[lid]
    return max((t for t in times if not any(abs(t - s) <= OWN_CALL_GAP for s in skip)), default=last)


def _note_text(item: OwnershipItem, display: Dict[str, str]) -> str:
    new = display.get(item.seller, item.seller)
    if item.kind == "assigned":
        did = "gaplashdi" if item.answered else "qoʻngʻiroq qildi (mijoz koʻtarmadi)"
        return f"{NOTE_PREFIX}: «Sotuvchi» boʻsh edi, {new} {did} va lid unga yozildi."
    old = display.get(item.previous, item.previous)
    return f"{NOTE_PREFIX}: {OWNERSHIP_DAYS} kundan ortiq aloqa boʻlmagan, {new} gaplashdi. «Sotuvchi» {old} → {new}."


def apply_change(session: Any, base: str, item: OwnershipItem, display: Dict[str, str], first_ts: int) -> bool:
    enum = SELLER_ENUMS.get(item.seller)
    if not enum:
        return False
    payload = {"custom_fields_values": [{"field_id": SELLER_FIELD_ID, "values": [{"enum_id": enum}]}]}
    if item.answered:
        from src.handlers.group_lead_crm import _is_seller_ownership_tag
        from src.services.core.crm.privacy_exclusions import is_private_contact

        current = _leads_by_ids(session, base, [item.lead_id])
        if len(current) != 1 or is_private_contact(lead_id=item.lead_id):
            return False
        lead = current[0]
        if not _is_open_sales_lead(lead) or seller_slug(lead) != item.previous:
            return False
        keep = []
        for tag in lead["_embedded"].get("tags", []):
            name = tag["name"]
            if _is_seller_ownership_tag(name):
                if tag_seller(name) not in (item.previous, item.seller):
                    return False
            else:
                keep.append({"name": name})
        payload["_embedded"] = {"tags": [*keep, {"name": item.seller.capitalize()}]}
    try:
        if item.kind == "reassigned" and item.lead_id in scheduled_callbacks(session, base, first_ts, item.lead_id):
            return False
    except Exception:
        logger.warning("[OWNERSHIP] callback recheck failed for %s", item.lead_id)
        return False
    resp = session.patch(f"{base}/api/v4/leads/{item.lead_id}", json=payload, timeout=30)
    resp.raise_for_status()
    try:
        note = session.post(f"{base}/api/v4/leads/{item.lead_id}/notes", json=[
            {"note_type": "common", "params": {"text": _note_text(item, display)}},
        ], timeout=30)
        note.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - izoh yozilmasa ham maydon oʻzgargan
        logger.warning("[OWNERSHIP] izoh yozilmadi %s: %s", item.lead_id, type(exc).__name__)
    return True


def _oisha_changed(session: Any, base: str, lead_id: int, ts: int) -> bool:
    notes = _get_paged(session, base, f"/api/v4/leads/{lead_id}/notes", [
        ("limit", 50), ("filter[note_type]", "common"), ("filter[updated_at][from]", ts - 900),
    ], "notes", max_pages=2)
    return any(str((n.get("params") or {}).get("text") or "").startswith(NOTE_PREFIX) for n in notes)


def early_changes(
    session: Any, base: str, calls: List[Dict[str, Any]], account_slugs: Dict[str, str], start_ts: int, end_ts: int,
) -> List[OwnershipItem]:
    """Oraliqda qoʻlda bir sotuvchidan boshqasiga oʻtkazilgan, 15 kun hali oʻtmagan lidlar."""
    events = _get_paged(session, base, "/api/v4/events", [
        ("limit", 100), ("filter[entity]", "lead"), ("filter[type][0]", CHANGE_EVENT),
        ("filter[created_at][from]", start_ts), ("filter[created_at][to]", end_ts - 1),
    ], "events", max_pages=5)
    changes = {}
    for ev in events:
        before, after = _changed_slug(ev.get("value_before")), _changed_slug(ev.get("value_after"))
        lid, ts = _int(ev.get("entity_id")), _int(ev.get("created_at"))
        if lid and ts and before != UNASSIGNED and after != UNASSIGNED and before != after:
            changes[lid] = (before, after, ts)  # bir lid uchun oxirgisi
    if not changes:
        return []
    leads = {_int(ld.get("id")): ld for ld in _leads_by_ids(session, base, changes)}
    contact_ids = {
        _int(c.get("id")) for ld in leads.values() for c in (ld.get("_embedded") or {}).get("contacts") or []
    } - {0}
    phones_by_contact: Dict[int, List[str]] = {}
    ids = sorted(contact_ids)
    for i in range(0, len(ids), 50):
        for c in _get_paged(session, base, "/api/v4/contacts", [("limit", 250), *[("filter[id][]", x) for x in ids[i:i + 50]]], "contacts", max_pages=2):
            phones_by_contact[_int(c.get("id"))] = _phones(c)
    out = []
    for lid, (before, after, ts) in sorted(changes.items()):
        lead = leads.get(lid)
        if not lead or not is_real_lead(lead) or _int(lead.get("pipeline_id")) != PIPELINE_ID:
            continue
        if _oisha_changed(session, base, lid, ts):
            continue
        phones = {p for c in (lead.get("_embedded") or {}).get("contacts") or [] for p in phones_by_contact.get(_int(c.get("id")), [])}
        own = [
            _int(c.get("start_time")) for c in calls
            if account_slugs.get(str(c.get("user_account") or "").lower()) == after and norm_phone(c.get("client_number")) in phones
        ]
        days = max(0, (ts - _prior_activity(session, base, lead, ts, skip=own)) // DAY)
        if days < OWNERSHIP_DAYS:
            out.append(OwnershipItem("early_change", lid, str(lead.get("name") or f"#{lid}"), after, before, days=days))
    return out


def _check_phone(
    session: Any, base: str, phone: str, caller: str, first_ts: int, attempts: Iterable[int] = (),
) -> Optional[OwnershipItem]:
    leads = open_leads_by_phone(session, base, phone)
    if len(leads) != 1 or seller_slug(leads[0]) == caller:
        return None
    lead = leads[0]
    current = seller_slug(lead)
    last = 0 if current == UNASSIGNED else _prior_activity(session, base, lead, first_ts, gap=60, attempts=attempts)
    item = decide(lead, caller, last, first_ts)
    if item and item.kind == "reassigned" and item.lead_id in scheduled_callbacks(session, base, first_ts, item.lead_id):
        return None
    return item


def run_ownership(
    calls: List[Dict[str, Any]], account_slugs: Dict[str, str], start_ts: int, end_ts: int,
    display: Optional[Dict[str, str]] = None, token: Optional[str] = None, session: Any = None,
    base: Optional[str] = None, mode: Optional[str] = None,
) -> Optional[List[OwnershipItem]]:
    """15 kun qoidasini qoʻllaydi. ``None`` - amoCRM oʻqilmadi; ``[]`` - hech narsa yoʻq."""
    mode = mode or ownership_mode()
    if mode == "off":
        return []
    display = display or {}
    try:
        token = token or read_access_token()
        if not token:
            logger.warning("[OWNERSHIP] amoCRM access token yoʻq yoki muddati oʻtgan")
            return None
        session = session or amo_session()
        session.headers.update({"Authorization": f"Bearer {token}"})
        base = base or _base_url()
        items: List[OwnershipItem] = []
        todo = hour_conversations(calls, account_slugs, start_ts, end_ts, connected_only=True)
        for phone, (caller, first_ts) in sorted(todo.items()):
            try:
                attempts = [
                    _int(c.get("start_time")) for c in calls
                    if account_slugs.get(str(c.get("user_account") or "").lower()) == caller
                    and norm_phone(c.get("client_number")) == phone and 0 < _int(c.get("start_time")) < first_ts
                    and _int(c.get("direction", 1)) == 1
                    and (not _answered(c) or _int(c.get("duration")) <= 0)
                ]
                item = _check_phone(session, base, phone, caller, first_ts, attempts)
            except Exception as exc:  # noqa: BLE001 - bitta raqam xatosi qolganlarini toʻxtatmaydi
                logger.warning("[OWNERSHIP] raqam tekshirilmadi: %s", type(exc).__name__)
                continue
            if item is None:
                continue
            if item.kind in ("assigned", "reassigned") and mode == "live":
                try:
                    item.applied = apply_change(session, base, item, display, first_ts)
                    if not item.applied:
                        continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[OWNERSHIP] maydon oʻzgarmadi %s: %s", item.lead_id, type(exc).__name__)
                    item.failed = True
            items.append(item)
        try:
            items += early_changes(session, base, calls, account_slugs, start_ts, end_ts)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[OWNERSHIP] qoʻlda oʻzgarishlar tekshirilmadi: %s", type(exc).__name__)
        return items
    except Exception as exc:  # noqa: BLE001 - hisobot yiqilmasligi kerak
        logger.warning("[OWNERSHIP] amoCRM oʻqilmadi: %s", type(exc).__name__)
        return None
