"""15 kun aloqasiz lidlar: avval egasi-sotuvchiga eslatma, keyin guruhga "kim oladi?".

Qoida (egasi, 2026-12-16): lid bilan 15 kun hech kim bogʻlanmagan boʻlsa, Oisha lidning
egasi-sotuvchisiga («Sotuvchi» maydoni) eslatadi. Eslatmadan keyin ham qoʻngʻiroq qilinmasa,
lid guruhga "kim oladi?" deb oʻrtaga tashlanadi. Birinchi gaplashgan sotuvchiga lid
``seller_ownership`` (15 kun qoidasi) orqali oʻzi oʻtadi.

Holat amoCRM izohlarida saqlanadi (sotuvchilar ham koʻradi):
- ``Oisha: 15 kun eslatma`` - sotuvchiga eslatildi;
- ``Oisha: kim oladi`` - guruhga tashlandi.

Kuniga bir marta (soatlik hisobotning ertalabki ishida) ishlaydi. Har sotuvchiga kuniga
``STALE_REMIND_LIMIT`` tadan (standart 10) eng eski lid eslatiladi, qolgani keyingi kunlarga.
``SELLER_OWNERSHIP_MODE=report`` boʻlsa izoh yozilmaydi, faqat roʻyxat chiqadi.
«Tinch qoʻyilsin» belgili lidlar (``quiet_tag``) oʻtkazib yuboriladi.
"""
from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src.services.call_analytics.contact_evidence import linked_calls, scheduled_callbacks
from src.services.call_analytics.sales_control import (
    PIPELINE_ID, UNASSIGNED, _base_url, _get_paged, _int, amo_session, is_real_lead, read_access_token,
    seller_slug,
)
from src.services.call_analytics.seller_ownership import (
    CLOSED_STATUSES, CONTACT_TYPES, DAY, OWNERSHIP_DAYS, _is_contact, ownership_mode,
)
from src.services.core.crm.quiet_tag import is_quiet_lead

logger = logging.getLogger(__name__)

REMIND_PREFIX = "Oisha: 15 kun eslatma"
OFFER_PREFIX = "Oisha: kim oladi"
GRACE_SEC = 20 * 3600  # eslatmadan keyin shuncha vaqt ichida qoʻngʻiroq boʻlmasa - guruhga


def remind_limit() -> int:
    try:
        return max(1, int(os.environ.get("STALE_REMIND_LIMIT") or 10))
    except ValueError:
        return 10


@dataclass
class StalePlan:
    remind: Dict[str, List[Tuple[int, str]]] = field(default_factory=dict)  # sotuvchi -> [(lead_id, nomi)]
    offer: List[Tuple[int, str, str]] = field(default_factory=list)  # (lead_id, nomi, oldingi sotuvchi)
    waiting: int = 0  # eslatilgan, muddati hali tugamagan
    offered_before: int = 0  # avval guruhga tashlangan, hali hech kim olmagan
    backlog: Dict[str, int] = field(default_factory=dict)  # bugun eslatilmay qolganlar
    applied: bool = False


# --- Sof hisob ------------------------------------------------------------------------------

def plan(
    leads: Iterable[Dict[str, Any]],
    events: Iterable[Dict[str, Any]],
    notes: Iterable[Dict[str, Any]],
    now: int,
    limit: int = 10,
    *,
    calls: Optional[Dict[int, List[int]]] = None,
    scheduled: Iterable[int] = (),
) -> StalePlan:
    """Kimga eslatish va nimani guruhga tashlashni hisoblaydi (amoCRMga tegmaydi)."""
    since = now - OWNERSHIP_DAYS * DAY
    # Raw call events include unanswered attempts. Only call notes establish a conversation.
    touched = {_int(e.get("entity_id")) for e in events if e.get("type") == "outgoing_chat_message"
               and _int(e.get("created_at")) >= since and _is_contact(e)}
    calls = calls or {}
    touched.update(lid for lid, times in calls.items() if any(since <= ts <= now for ts in times))
    protected = set(scheduled)
    reminded: Dict[int, int] = {}
    offered = set()
    for n in notes:
        text = str((n.get("params") or {}).get("text") or "")
        lid, ts = _int(n.get("entity_id")), _int(n.get("created_at"))
        if ts < since:
            continue
        # A previous false warning cannot authorize a later offer once the call ages out.
        if any(ts - OWNERSHIP_DAYS * DAY <= call <= ts for call in calls.get(lid, ())):
            continue
        if text.startswith(OFFER_PREFIX):
            offered.add(lid)
        elif text.startswith(REMIND_PREFIX):
            reminded[lid] = max(reminded.get(lid, 0), ts)
    out = StalePlan()
    silent = sorted(
        (ld for ld in leads
         if is_real_lead(ld) and not is_quiet_lead(ld) and _int(ld.get("pipeline_id")) == PIPELINE_ID
         and _int(ld.get("status_id")) not in CLOSED_STATUSES
         and seller_slug(ld) != UNASSIGNED and _int(ld.get("created_at")) <= since
         and _int(ld.get("id")) not in touched and _int(ld.get("id")) not in protected),
        key=lambda ld: _int(ld.get("updated_at")),
    )
    for ld in silent:
        lid, name, owner = _int(ld.get("id")), str(ld.get("name") or f"#{_int(ld.get('id'))}"), seller_slug(ld)
        if lid in offered:
            out.offered_before += 1
        elif lid in reminded:
            if now - reminded[lid] >= GRACE_SEC:
                out.offer.append((lid, name, owner))
            else:
                out.waiting += 1
        elif len(out.remind.get(owner, [])) < limit:
            out.remind.setdefault(owner, []).append((lid, name))
        else:
            out.backlog[owner] = out.backlog.get(owner, 0) + 1
    return out


# --- amoCRM ---------------------------------------------------------------------------------

def _fetch(session: Any, base: str, now: int) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    since = now - OWNERSHIP_DAYS * DAY
    leads = _get_paged(session, base, "/api/v4/leads", [
        ("limit", 250), ("filter[pipeline_id][]", PIPELINE_ID), ("with", "contacts"),
    ], "leads", max_pages=40, strict=True)
    events = _get_paged(session, base, "/api/v4/events", [
        ("limit", 100), ("filter[entity]", "lead"), ("filter[created_at][from]", since),
        *[(f"filter[type][{i}]", t) for i, t in enumerate(CONTACT_TYPES)],
    ], "events", max_pages=300, strict=True)
    notes = _get_paged(session, base, "/api/v4/leads/notes", [
        ("limit", 250), ("filter[note_type]", "common"), ("filter[updated_at][from]", since),
    ], "notes", max_pages=60, strict=True)
    return leads, events, notes


def _note(session: Any, base: str, lead_id: int, text: str) -> None:
    resp = session.post(f"{base}/api/v4/leads/{lead_id}/notes", json=[
        {"note_type": "common", "params": {"text": text}},
    ], timeout=30)
    resp.raise_for_status()


def _write_notes(session: Any, base: str, p: StalePlan, display: Dict[str, str]) -> None:
    for owner, rows in p.remind.items():
        who = display.get(owner, owner)
        for lid, _ in rows:
            _note(session, base, lid, f"{REMIND_PREFIX}: oxirgi {OWNERSHIP_DAYS} kunda aloqa qaydi topilmadi. "
                                      f"{who}ga guruh orqali eslatma yuborildi.")
    for lid, _, owner in p.offer:
        _note(session, base, lid, f"{OFFER_PREFIX}: eslatmadan keyin ham aloqa qaydi topilmadi. "
                                  f"Guruhga taklif yuborildi. Avvalgi sotuvchi — {display.get(owner, owner)}.")


def _batches(p: StalePlan, offer_limit: int) -> Iterable[StalePlan]:
    """Do not record omitted leads or the following seller's still-unsent digest."""
    for slug, rows in sorted(p.remind.items()):
        yield StalePlan(remind={slug: rows}, backlog={slug: p.backlog.get(slug, 0)})
    if p.offer and offer_limit > 0:
        yield StalePlan(offer=p.offer[:offer_limit])


def _subset(batch: StalePlan, ids: set[int]) -> StalePlan:
    out = StalePlan(backlog=batch.backlog)
    for owner, rows in batch.remind.items():
        picked = [row for row in rows if row[0] in ids]
        if picked:
            out.remind[owner] = picked
    out.offer = [row for row in batch.offer if row[0] in ids]
    return out


def _reserve(batch: StalePlan, journal: Path, now: int) -> tuple[set[int], set[int]]:
    """Atomically reserve each lead before sending. An interrupted send is unknown until next day."""
    owners = {lid: owner for owner, rows in batch.remind.items() for lid, _ in rows}
    owners.update({lid: owner for lid, _, owner in batch.offer})
    kind = "offer" if batch.offer else "remind"
    fresh, sent = set(), set()
    day = (now + 5 * 3600) // DAY
    journal.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
            lid INTEGER PRIMARY KEY, owner TEXT, kind TEXT, day INTEGER, state TEXT)""")
        db.execute("DELETE FROM deliveries WHERE day < ?", (day - 1,))
        for lid, owner in owners.items():
            last = db.execute("SELECT owner, kind, day, state FROM deliveries WHERE lid=?", (lid,)).fetchone()
            if last and last[:2] == (owner, kind) and (
                last[3] == "sent" or (last[3] == "marking" and last[2] < day)
            ):
                sent.add(lid)
            elif not last or last[2] < day:
                fresh.add(lid)
            else:
                continue
            db.execute("INSERT OR REPLACE INTO deliveries VALUES(?,?,?,?,?)",
                       (lid, owner, kind, day, "marking" if lid in sent else "reserved"))
    return fresh, sent


def _mark(journal: Path, ids: set[int], state: str) -> None:
    with closing(sqlite3.connect(journal)) as db, db:
        db.executemany("UPDATE deliveries SET state=? WHERE lid=?", [(state, lid) for lid in ids])


def _deliver(session, base, batch, display, publish, journal, now) -> bool:
    if journal is None:
        publish(batch)
        try:
            _write_notes(session, base, batch, display)
            return True
        except Exception as exc:
            logger.warning("[STALE] izoh yozilmadi: %s", type(exc).__name__)
            return False
    fresh, sent = _reserve(batch, journal, now)
    if fresh:
        publish(_subset(batch, fresh))
        _mark(journal, fresh, "marking")
    ok = bool(fresh or sent)
    recorded = set()
    for lid in sorted(sent | fresh):
        try:
            _write_notes(session, base, _subset(batch, {lid}), display)
            recorded.add(lid)
        except Exception as exc:
            # Retry only a confirmed delivery's missing marker, never its Telegram message.
            _mark(journal, {lid}, "sent")
            logger.warning("[STALE] izoh yozilmadi: %s", type(exc).__name__)
            ok = False
    if recorded:
        _mark(journal, recorded, "recorded")
    return ok


def run_stale(
    now: int,
    display: Optional[Dict[str, str]] = None,
    token: Optional[str] = None,
    session: Any = None,
    base: Optional[str] = None,
    mode: Optional[str] = None,
    *,
    publish: Optional[Callable[[StalePlan], None]] = None,
    offer_limit: int = 16,
    journal: Optional[Path] = None,
) -> Optional[StalePlan]:
    """No writes unless the live publisher returns successfully for that batch."""
    mode = mode or ownership_mode()
    if mode == "off":
        return None
    display = display or {}
    try:
        token = token or read_access_token()
        if not token:
            logger.warning("[STALE] amoCRM access token yoʻq yoki muddati oʻtgan")
            return None
        session = session or amo_session()
        session.headers.update({"Authorization": f"Bearer {token}"})
        base = base or _base_url()
        leads, events, notes = _fetch(session, base, now)
        # Include the quiet period preceding each still-actionable reminder.
        calls = linked_calls(session, base, leads, now - 2 * OWNERSHIP_DAYS * DAY, now + 1)
        pending = scheduled_callbacks(session, base, now)
        p = plan(leads, events, notes, now, limit=remind_limit(), calls=calls, scheduled=pending)
    except Exception as exc:  # noqa: BLE001 - hisobot yiqilmasligi kerak
        logger.warning("[STALE] amoCRM oʻqilmadi: %s", type(exc).__name__)
        return None
    if mode == "live" and publish is not None:
        p.applied = len(p.offer) <= offer_limit
        for batch in _batches(p, offer_limit):
            if not _deliver(session, base, batch, display, publish, journal, now):
                p.applied = False
    return p
