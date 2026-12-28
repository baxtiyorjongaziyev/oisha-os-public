"""Gaplashilgan, lekin «Telefon koʻtarmadi» bosqichida qolib ketgan bitimlar.

Qoida (egasi, 2026-12-28): mijoz bilan mazmunli gaplashilgan boʻlsa, bitim «Mazmunli suhbat»ga
oʻtadi. Suhbatdan keyingi avtomatika (``crm_automation_hook``) har qoʻngʻiroqqa bir marta qaraydi:
sotuvchi bitimni keyin orqaga qoʻysa yoki tahlil tushmay qolsa, bitim shu yerda qolib ketadi.
Bu modul soatlik "Sotuv nazorati" bilan ishlab, oxirgi ``WINDOW_DAYS`` kunni qayta tekshiradi.

Dalil (Moizvonki qoʻngʻirogʻi va ``call_analyses``), eng yangi suhbatdan boshlab:
- material, uchrashuv, KP yoki toʻlov kelishilgan - oʻtadi;
- qayta qoʻngʻiroq yoki oʻylab koʻradi - faqat ``MIN_TALK_SEC`` dan uzun boʻlsa ("bandman" emas);
- rad etgan - oʻtmaydi; natija aniqlanmagan - oldingi suhbatga qaraladi;
- tahlil yoʻq - ``NO_ANALYSIS_SEC`` dan uzun va tahlilga ``ANALYSIS_WAIT`` vaqt berilgan boʻlsa oʻtadi.

Sotuvchi suhbatdan keyin bitimni 3-bosqichdan 2-bosqichga oʻzi qaytargan boʻlsa, unga tegilmaydi.
``TALK_STAGE_MODE``: ``live`` (standart), ``report`` (faqat roʻyxat), ``off``.
"""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.services.call_analytics.crm_automation_config import STATUS_ALOQA, STATUS_KVALIFIKATSIYA
from src.services.call_analytics.sales_control import (
    PIPELINE_ID, _answered, _base_url, _get_paged, _int, is_real_lead, norm_phone, read_access_token,
)
from src.services.call_analytics.seller_ownership import _leads_by_ids, _phones, contact_blocked
from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.crm.quiet_tag import is_quiet_lead
from src.services.core.sales_playbook import (
    OUTCOME_FOLLOW_UP, OUTCOME_MATERIALS, OUTCOME_MEETING, OUTCOME_PAYMENT, OUTCOME_PROPOSAL,
    OUTCOME_REFUSED, OUTCOME_THINKING,
)

logger = logging.getLogger(__name__)

WINDOW_DAYS = 14
MIN_TALK_SEC = 120
NO_ANALYSIS_SEC = 180
ANALYSIS_WAIT = 24 * 3600
CREATED_GAP = 3600
MAX_MOVES = 20  # bir ishda; qolgani keyingi soatda
NOTE_PREFIX = "Oisha: suhbat bosqichi"
AGREED = frozenset({OUTCOME_MATERIALS, OUTCOME_MEETING, OUTCOME_PROPOSAL, OUTCOME_PAYMENT})
TALKED = frozenset({OUTCOME_FOLLOW_UP, OUTCOME_THINKING})


@dataclass
class TalkMove:
    lead_id: int
    lead_name: str
    talk_ts: int
    seconds: int
    analyzed: bool
    applied: bool = False
    failed: bool = False


def talk_stage_mode() -> str:
    mode = (os.environ.get("TALK_STAGE_MODE") or "live").strip().lower()
    return mode if mode in {"off", "report", "live"} else "report"


# --- Sof hisob ------------------------------------------------------------------------------

def find_talk(calls: Iterable[Dict[str, Any]], outcomes: Dict[str, str], now: int) -> Optional[Tuple[Dict[str, Any], bool]]:
    """Bitimni oʻtkazishga asos boʻladigan suhbat va u tahlil qilinganmi; asos yoʻq boʻlsa ``None``.

    ``outcomes``: ``{Moizvonki db_call_id: tahlil natijasi}``.
    """
    talks = [c for c in calls if _answered(c) and _int(c.get("duration")) > 0]
    for call in sorted(talks, key=lambda c: _int(c.get("start_time")), reverse=True):
        seconds, outcome = _int(call.get("duration")), outcomes.get(str(call.get("db_call_id")))
        if outcome == OUTCOME_REFUSED:
            return None
        if outcome in AGREED or (outcome in TALKED and seconds >= MIN_TALK_SEC):
            return call, True
        if outcome is None and now - _int(call.get("start_time")) < ANALYSIS_WAIT:
            if seconds >= MIN_TALK_SEC:
                return None  # yangi suhbat tahlili kutilmoqda: rad boʻlishi mumkin
        elif outcome is None and seconds >= NO_ANALYSIS_SEC:
            return call, False
    return None


def returned_by_hand(events: Iterable[Dict[str, Any]], lead_id: int, since: int) -> bool:
    """Suhbatdan keyin bitim 3-bosqichdan 2-bosqichga qaytarilganmi."""
    def status(ev: Dict[str, Any], key: str) -> int:
        return next((_int((v.get("lead_status") or {}).get("id")) for v in ev.get(key) or []), 0)

    return any(
        _int(ev.get("entity_id")) == lead_id and _int(ev.get("created_at")) >= since
        and status(ev, "value_before") == STATUS_KVALIFIKATSIYA and status(ev, "value_after") == STATUS_ALOQA
        for ev in events
    )


# --- amoCRM va baza -------------------------------------------------------------------------

async def load_outcomes() -> Dict[str, str]:
    """Qoʻngʻiroq ID -> natija; bir qoʻngʻiroq qayta tahlil qilingan boʻlsa, oxirgisi."""
    from src.database_pool import db_pool

    rows = await db_pool.execute("SELECT call_id, outcome FROM call_analyses WHERE call_id IS NOT NULL ORDER BY id")
    return {str(r["call_id"]): str(r["outcome"] or "") for r in rows}


def _blocked(contact: Optional[Dict[str, Any]]) -> bool:
    """Maxfiy yoki mijoz boʻlmagan kontakt; oʻqilmagan kontakt ham oʻtkazilmaydi."""
    if contact is None or contact_blocked(contact):
        return True
    raw = [str(v.get("value") or "") for f in contact.get("custom_fields_values") or []
           if str(f.get("field_code") or "").upper() == "PHONE" for v in f.get("values") or []]
    return any(is_private_contact(phone=p) or is_private_contact(phone=norm_phone(p)) for p in raw)


def _contacts(session: Any, base: str, leads: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    ids = sorted({_int(c.get("id")) for ld in leads for c in (ld.get("_embedded") or {}).get("contacts") or []})
    out: Dict[int, Dict[str, Any]] = {}
    for i in range(0, len(ids), 50):
        for c in _get_paged(session, base, "/api/v4/contacts", [
            ("limit", 250), *[("filter[id][]", x) for x in ids[i:i + 50]],
        ], "contacts", max_pages=2):
            out[_int(c.get("id"))] = c
    return out


def _candidates(session: Any, base: str, calls: Iterable[Dict[str, Any]], outcomes: Dict[str, str], now: int) -> List[TalkMove]:
    leads = [ld for ld in _get_paged(session, base, "/api/v4/leads", [
        ("limit", 250), ("with", "contacts"), ("filter[statuses][0][pipeline_id]", PIPELINE_ID),
        ("filter[statuses][0][status_id]", STATUS_ALOQA),
    ], "leads", max_pages=10) if is_real_lead(ld) and not is_quiet_lead(ld)]
    contacts = _contacts(session, base, leads)
    by_phone = defaultdict(list)
    for c in calls:
        by_phone[norm_phone(c.get("client_number"))].append(c)
    out = []
    for ld in leads:
        lid = _int(ld.get("id"))
        cards = [contacts.get(_int(c.get("id"))) for c in (ld.get("_embedded") or {}).get("contacts") or []]
        if is_private_contact(lead_id=lid) or any(_blocked(c) for c in cards):
            continue
        phones = {p for c in cards for p in _phones(c) if len(p) >= 9}
        # Bitim ochilishidan oldingi suhbat boshqa bitimniki. Qoʻngʻiroqdan ochilgan lid biroz kech yaratiladi.
        since = _int(ld.get("created_at")) - CREATED_GAP
        found = find_talk([c for p in phones for c in by_phone[p] if _int(c.get("start_time")) >= since], outcomes, now)
        if found:
            call, analyzed = found
            out.append(TalkMove(lid, str(ld.get("name") or f"#{lid}"), _int(call.get("start_time")),
                                _int(call.get("duration")), analyzed))
    return out


def _status_events(session: Any, base: str, lead_ids: List[int], since: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i in range(0, len(lead_ids), 10):  # amoCRM bir soʻrovda 10 tagacha entity_id oladi
        out += _get_paged(session, base, "/api/v4/events", [
            ("limit", 100), ("filter[entity]", "lead"), ("filter[type]", "lead_status_changed"),
            ("filter[created_at][from]", since), *[("filter[entity_id][]", x) for x in lead_ids[i:i + 10]],
        ], "events", max_pages=5)
    return out


def _apply(session: Any, base: str, item: TalkMove) -> bool:
    current = _leads_by_ids(session, base, [item.lead_id])
    if len(current) != 1 or _int(current[0].get("status_id")) != STATUS_ALOQA:
        return False  # shu orada kimdir oʻzi oʻtkazgan
    resp = session.patch(f"{base}/api/v4/leads/{item.lead_id}",
                         json={"pipeline_id": PIPELINE_ID, "status_id": STATUS_KVALIFIKATSIYA}, timeout=30)
    resp.raise_for_status()
    basis = "suhbat tahlili" if item.analyzed else "suhbat davomiyligi, tahlil yoʻq"
    try:
        session.post(f"{base}/api/v4/leads/{item.lead_id}/notes", json=[{"note_type": "common", "params": {"text": (
            f"{NOTE_PREFIX}: mijoz bilan {item.seconds // 60} daq. {item.seconds % 60} son. gaplashilgan, "
            f"bitim «Mazmunli suhbat»ga oʻtkazildi (asos: {basis}).")}}], timeout=30).raise_for_status()
    except Exception as exc:  # noqa: BLE001 - izoh yozilmasa ham bosqich oʻzgargan
        logger.warning("[TALK STAGE] izoh yozilmadi %s: %s", item.lead_id, type(exc).__name__)
    return True


def run_talk_stage(
    calls: Iterable[Dict[str, Any]],
    outcomes: Dict[str, str],
    now: int,
    token: Optional[str] = None,
    session: Any = None,
    base: Optional[str] = None,
    mode: Optional[str] = None,
) -> Optional[List[TalkMove]]:
    """Oʻtkazilgan (yoki ``report`` da oʻtishi kerak) bitimlar. ``None`` - amoCRM oʻqilmadi."""
    mode = mode or talk_stage_mode()
    if mode == "off":
        return []
    try:
        import requests

        token = token or read_access_token()
        if not token:
            logger.warning("[TALK STAGE] amoCRM access token yoʻq yoki muddati oʻtgan")
            return None
        session = session or requests.Session()
        session.headers.update({"Authorization": f"Bearer {token}"})
        base = base or _base_url()
        items = _candidates(session, base, calls, outcomes, now)
        if items:
            events = _status_events(session, base, [i.lead_id for i in items], min(i.talk_ts for i in items))
            items = [i for i in items if not returned_by_hand(events, i.lead_id, i.talk_ts)][:MAX_MOVES]
    except Exception as exc:  # noqa: BLE001 - hisobot yiqilmasligi kerak
        logger.warning("[TALK STAGE] amoCRM oʻqilmadi: %s", type(exc).__name__)
        return None
    if mode != "live":
        return items
    for item in items:
        try:
            item.applied = _apply(session, base, item)
        except Exception as exc:  # noqa: BLE001 - bitta bitim xatosi qolganini toʻxtatmaydi
            logger.warning("[TALK STAGE] bosqich oʻzgarmadi %s: %s", item.lead_id, type(exc).__name__)
            item.failed = True
    return [i for i in items if i.applied or i.failed]
