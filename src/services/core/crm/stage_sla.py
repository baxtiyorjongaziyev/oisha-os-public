"""Sotuv Boʻlimi voronkasi (11162698) uchun bosqich SLA nazorati va "qotgan sdelkalar" hisoboti.

Owner tasdiqlagan SLA (Asia/Tashkent, 2026-12-08):
  1. Murojaat qildi (89067962)        - 15 daqiqada birinchi aloqa, boʻlmasa rahbarga signal.
  2. Telefon koʻtarmadi (87609518)    - 3 kun; signal. Avtoyopish (143, "Aloqa qilib boʻlmadi")
                                         faqat STAGE_SLA_AUTO_CLOSE=1 boʻlsa (default oʻchiq).
  3. Mazmunli suhbat (87609522)       - 3 kun; menejerga vazifa, yana 1 kun oʻtsa rahbarga signal.
  4. Uchrashuvga kelishuv (87609526)  - uchrashuv sanasi oʻtib ketsa signal.
  5. Real uchrashuv (89380154)        - 1 kunda KP yuborilib 6-bosqichga oʻtmasa signal.
  6. Kelishuv / KP va Toʻlov (88871066) - 7 kun; signal. Byudjet 0 boʻlsa ham signal.

Rejim: STAGE_SLA_MODE = off | shadow (default) | live.
  shadow - hech narsa yuborilmaydi va CRMga yozilmaydi, faqat log (dry-run: scripts/stage_sla_dry_run.py).
  live   - signal/hisobot Telegramga, 3-bosqich vazifasi amoCRMga.
"""

from __future__ import annotations

import html
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from src.private_identity import real_id, real_text
from src.services.core.crm.quiet_tag import is_quiet_lead
from src.services.core.crm.staff_address import address_name

logger = logging.getLogger("StageSLA")

PIPELINE_ID = 11162698
ST_NEW = 89067962
ST_NO_ANSWER = 87609518
ST_TALK = 87609522
ST_MEETING_AGREED = 87609526
ST_MEETING_DONE = 89380154
ST_PROPOSAL = 88871066
ST_LOST = 143
SLA_STATUSES = (ST_NEW, ST_NO_ANSWER, ST_TALK, ST_MEETING_AGREED, ST_MEETING_DONE, ST_PROPOSAL)

SELLER_FIELD_ID = 1559389  # "Sotuvchi" (select)
FOLLOWUP_DATE_FIELD_ID = 1552247  # "Qayta aloqa sanasi" - uchrashuv sanasi maydoni yoʻq
LOSS_REASON_NO_CONTACT = 24466622  # "Aloqa qilib boʻlmadi"

SALES_GROUP_ID = real_id(-1009000001001)
SELLER_TOPICS: Dict[str, int] = {real_text("sigmona"): 2976, real_text("omeganzerin"): 120, real_text("tetamura"): 122}
SELLER_NAMES: Dict[str, str] = {real_text("sigmona"): real_text("Sigmona"), real_text("omeganzerin"): real_text("Omeganzerin"), real_text("tetamura"): real_text("Tetamura")}
_FIELD_TO_SLUG = {real_text("sigmon"): real_text("sigmona"), real_text("sigmona"): real_text("sigmona"), real_text("tetamura"): real_text("tetamura"), real_text("omeganzerin"): real_text("omeganzerin")}

MIN, HOUR, DAY = 60, 3600, 86400
REPORT_HOUR = 9
MAX_LINES_PER_SECTION = 25
MAX_TASKS_PER_CYCLE = 20

STAGE_NAMES = {
    ST_NEW: "1. Murojaat qildi",
    ST_NO_ANSWER: "2. Telefon koʻtarmadi",
    ST_TALK: "3. Mazmunli suhbat",
    ST_MEETING_AGREED: "4. Uchrashuvga kelishuv",
    ST_MEETING_DONE: "5. Real uchrashuv",
    ST_PROPOSAL: "6. KP va toʻlov",
}


@dataclass
class Signal:
    lead_id: int
    kind: str  # first_contact | no_answer | talk_task | talk_escalate | meeting_overdue | kp_overdue | proposal_overdue | zero_budget
    reason: str
    lead_name: str = ""
    seller: Optional[str] = None
    price: int = 0
    entered_ts: int = 0


def get_mode() -> str:
    mode = (os.getenv("STAGE_SLA_MODE") or "shadow").strip().lower()
    return mode if mode in {"off", "shadow", "live"} else "shadow"


def auto_close_enabled() -> bool:
    return (os.getenv("STAGE_SLA_AUTO_CLOSE") or "0").strip().lower() in {"1", "true", "yes"}


# --- sof funksiyalar (testlanadi) ---------------------------------------------------------

def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _field_value(lead: Dict[str, Any], field_id: int) -> Any:
    for f in lead.get("custom_fields_values") or []:
        if _int(f.get("field_id")) == field_id:
            vals = f.get("values") or []
            return vals[0].get("value") if vals else None
    return None


def seller_of(lead: Dict[str, Any]) -> Optional[str]:
    """Sotuvchi maydoni (1559389), boʻlmasa teg boʻyicha sotuvchi slug."""
    raw = str(_field_value(lead, SELLER_FIELD_ID) or "").strip().lower()
    if raw in _FIELD_TO_SLUG:
        return _FIELD_TO_SLUG[raw]
    try:
        from src.services.core.crm.team_roster import get_lead_assigned_seller

        staff = get_lead_assigned_seller(lead)
    except Exception as e:  # noqa: BLE001
        logger.debug("[STAGE_SLA] tag seller lookup failed: %s", e)
        return None
    slug = (getattr(staff, "slug", "") or "").lower() if staff else ""
    return slug if slug in SELLER_TOPICS else None


def stage_entered_at(lead: Dict[str, Any], entered: Dict[int, int]) -> int:
    """Bosqichga kirgan vaqt: oxirgi lead_status_changed event, boʻlmasa created_at."""
    return entered.get(_int(lead.get("id"))) or _int(lead.get("created_at"))


def entered_map_from_events(events: Iterable[Dict[str, Any]]) -> Dict[int, int]:
    out: Dict[int, int] = {}
    for ev in events:
        lid, ts = _int(ev.get("entity_id")), _int(ev.get("created_at"))
        if lid and ts > out.get(lid, 0):
            out[lid] = ts
    return out


def tasks_by_lead(tasks: Iterable[Dict[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    out: Dict[int, List[Dict[str, Any]]] = {}
    for t in tasks:
        if t.get("entity_type") == "leads" and not t.get("is_completed"):
            out.setdefault(_int(t.get("entity_id")), []).append(t)
    return out


def evaluate_lead(lead: Dict[str, Any], entered_ts: int, lead_tasks: List[Dict[str, Any]], now_ts: int) -> List[Signal]:
    status = _int(lead.get("status_id"))
    if _int(lead.get("pipeline_id")) != PIPELINE_ID or status not in SLA_STATUSES or is_quiet_lead(lead):
        return []
    age = now_ts - entered_ts if entered_ts else 0
    base = {
        "lead_id": _int(lead.get("id")),
        "lead_name": str(lead.get("name") or ""),
        "seller": seller_of(lead),
        "price": _int(lead.get("price")),
        "entered_ts": entered_ts,
    }
    out: List[Signal] = []
    if status == ST_NEW and age > 15 * MIN:
        out.append(Signal(kind="first_contact", reason=f"{_fmt_age(age)} birinchi aloqasiz", **base))
    elif status == ST_NO_ANSWER and age > 3 * DAY:
        out.append(Signal(kind="no_answer", reason=f"{_fmt_age(age)} javobsiz (3 kun limiti)", **base))
    elif status == ST_TALK and age > 3 * DAY:
        out.append(Signal(kind="talk_task", reason=f"{_fmt_age(age)} suhbat bosqichida", **base))
        if age > 4 * DAY:
            out.append(Signal(kind="talk_escalate", reason=f"{_fmt_age(age)} suhbatda, vazifadan keyin ham siljimadi", **base))
    elif status == ST_MEETING_AGREED:
        meeting_ts = _int(_field_value(lead, FOLLOWUP_DATE_FIELD_ID))
        deadlines = [_int(t.get("complete_till")) for t in lead_tasks]
        latest = max([meeting_ts, *deadlines]) if (meeting_ts or deadlines) else 0
        if latest and latest < now_ts:
            out.append(Signal(kind="meeting_overdue", reason=f"uchrashuv sanasi {_fmt_age(now_ts - latest)} oldin oʻtgan", **base))
        elif not latest and age > 1 * DAY:
            out.append(Signal(kind="meeting_overdue", reason="uchrashuv sanasi ham, vazifa ham yoʻq", **base))
    elif status == ST_MEETING_DONE and age > 1 * DAY:
        out.append(Signal(kind="kp_overdue", reason=f"uchrashuvdan {_fmt_age(age)} oʻtdi, KP yuborilmagan", **base))
    elif status == ST_PROPOSAL:
        if age > 7 * DAY:
            out.append(Signal(kind="proposal_overdue", reason=f"{_fmt_age(age)} KP/toʻlov bosqichida", **base))
        if base["price"] <= 0:
            out.append(Signal(kind="zero_budget", reason="Byudjet 0 soʻm", **base))
    return out


def evaluate(leads: Iterable[Dict[str, Any]], entered: Dict[int, int], by_lead: Dict[int, List[Dict[str, Any]]], now_ts: int) -> List[Signal]:
    out: List[Signal] = []
    for lead in leads:
        out.extend(evaluate_lead(lead, stage_entered_at(lead, entered), by_lead.get(_int(lead.get("id")), []), now_ts))
    return out


def _fmt_age(sec: int) -> str:
    if sec >= DAY:
        return f"{sec // DAY} kun"
    if sec >= HOUR:
        return f"{sec // HOUR} soat"
    return f"{max(sec // MIN, 1)} daqiqa"


def _lead_link(lead_id: int, name: str, subdomain: str) -> str:
    label = html.escape(name or f"#{lead_id}")[:60]
    return f'<a href="https://{subdomain}.amocrm.ru/leads/detail/{lead_id}">{label}</a>'


def format_signals(signals: List[Signal], subdomain: str) -> Optional[str]:
    leader = [s for s in signals if s.kind != "talk_task"]
    leader.sort(key=lambda s: s.price, reverse=True)
    if not leader:
        return None
    lines = ["🚨 <b>Bosqich SLA buzildi</b>"]
    for s in leader[: MAX_LINES_PER_SECTION * 2]:
        who = address_name(s.seller, SELLER_NAMES.get(s.seller or "", "sotuvchisiz"))
        lines.append(f"• {_lead_link(s.lead_id, s.lead_name, subdomain)} ({who}): {html.escape(s.reason)}")
    if len(leader) > MAX_LINES_PER_SECTION * 2:
        lines.append(f"… yana {len(leader) - MAX_LINES_PER_SECTION * 2} ta")
    return "\n".join(lines)


def stuck_leads(leads: Iterable[Dict[str, Any]], by_lead: Dict[int, List[Dict[str, Any]]], now_ts: int) -> List[Tuple[Dict[str, Any], str]]:
    """Ochiq vazifasi yoʻq yoki faqat muddati oʻtgan vazifali ochiq sdelkalar."""
    out = []
    for lead in leads:
        if _int(lead.get("pipeline_id")) != PIPELINE_ID or _int(lead.get("status_id")) in (142, ST_LOST):
            continue
        if is_quiet_lead(lead):
            continue
        tasks = by_lead.get(_int(lead.get("id")), [])
        if not tasks:
            out.append((lead, "vazifa yoʻq"))
        elif all(_int(t.get("complete_till")) < now_ts for t in tasks):
            oldest = min(_int(t.get("complete_till")) for t in tasks)
            out.append((lead, f"vazifa {_fmt_age(now_ts - oldest)} kechikkan"))
    return out


def build_stuck_report(leads: List[Dict[str, Any]], by_lead: Dict[int, List[Dict[str, Any]]], now: datetime, subdomain: str) -> Dict[str, str]:
    """slug -> HTML. Sotuvchisiz sdelkalar "_none" kaliti ostida (umumiy topicga)."""
    groups: Dict[str, List[Tuple[Dict[str, Any], str]]] = {}
    for lead, why in stuck_leads(leads, by_lead, int(now.timestamp())):
        groups.setdefault(seller_of(lead) or "_none", []).append((lead, why))
    out: Dict[str, str] = {}
    for slug, items in groups.items():
        items.sort(key=lambda it: _int(it[0].get("price")), reverse=True)
        who = address_name(slug, SELLER_NAMES.get(slug, "Sotuvchi belgilanmagan"))
        lines = [f"🧊 <b>Qotgan sdelkalar — {who}</b> ({now:%d.%m.%Y}): {len(items)} ta"]
        for lead, why in items[:MAX_LINES_PER_SECTION]:
            stage = STAGE_NAMES.get(_int(lead.get("status_id")), "boshqa bosqich")
            lines.append(f"• {_lead_link(_int(lead.get('id')), str(lead.get('name') or ''), subdomain)} — {stage}, {why}")
        if len(items) > MAX_LINES_PER_SECTION:
            lines.append(f"… yana {len(items) - MAX_LINES_PER_SECTION} ta")
        lines.append("Har biriga bugun keyingi qadam va muddatli vazifa qoʻying.")
        out[slug] = "\n".join(lines)
    return out


# --- amoCRM maʼlumot olish ----------------------------------------------------------------

async def fetch_snapshot(amocrm: Any, now_ts: int) -> Tuple[List[Dict[str, Any]], Dict[int, int], Dict[int, List[Dict[str, Any]]]]:
    from src.services.command_center.daily_closing import _amo_get_paged

    params: List[Tuple[str, Any]] = [("limit", 250), ("filter[pipeline_id]", PIPELINE_ID)]
    leads, ok = await _amo_get_paged(amocrm, "/api/v4/leads", params, "leads", max_pages=20)
    if not ok:
        raise RuntimeError("amoCRM leads fetch failed")
    leads = [ld for ld in leads if _int(ld.get("status_id")) not in (142, ST_LOST)]
    ev_params: List[Tuple[str, Any]] = [
        ("limit", 100),
        ("filter[type]", "lead_status_changed"),
        ("filter[entity]", "lead"),
        ("filter[created_at][from]", now_ts - 30 * DAY),
    ]
    events, _ok = await _amo_get_paged(amocrm, "/api/v4/events", ev_params, "events", max_pages=40)
    tasks = await amocrm.get_tasks(is_completed=False)
    return leads, entered_map_from_events(events), tasks_by_lead(tasks or [])


# --- ishga tushirish ----------------------------------------------------------------------

async def _send(bot: Any, chat_id: int, text: str, thread_id: Optional[int] = None) -> None:
    await bot.send_message(chat_id=chat_id, text=text, message_thread_id=thread_id, parse_mode="HTML", disable_web_page_preview=True)


def _leader_chat() -> Optional[int]:
    raw = os.getenv("STAGE_SLA_LEADER_CHAT_ID")
    if raw:
        return _int(raw) or None
    try:
        from src import config

        return _int(getattr(config, "OWNER_ID", 0)) or None
    except Exception:  # noqa: BLE001
        return None


async def _auto_close(amocrm: Any, lead_id: int) -> bool:
    import asyncio

    import requests

    body = [{"id": lead_id, "status_id": ST_LOST, "pipeline_id": PIPELINE_ID, "loss_reason_id": LOSS_REASON_NO_CONTACT}]
    resp = await asyncio.to_thread(
        requests.patch, f"{amocrm.base_url}/api/v4/leads", headers=amocrm._get_headers(), json=body, timeout=30
    )
    return getattr(resp, "status_code", 0) == 200


async def run_stage_sla(amocrm: Any, db: Any, bot: Any, now: datetime, mode: Optional[str] = None) -> Dict[str, Any]:
    """Bitta tsikl: signallar (har lid+tur+bosqichga kirish uchun 1 marta) va ertalabki hisobot (kuniga 1)."""
    from src.time_utils import is_quiet_hours

    mode = mode or get_mode()
    result: Dict[str, Any] = {"mode": mode, "signals": [], "reports": {}, "sent": 0, "tasks": 0, "closed": 0}
    if mode == "off" or is_quiet_hours(now):
        return result
    now_ts = int(now.timestamp())
    day = now.strftime("%Y-%m-%d")
    subdomain = getattr(amocrm, "subdomain", None) or "jonbranding"
    leads, entered, by_lead = await fetch_snapshot(amocrm, now_ts)
    signals = evaluate(leads, entered, by_lead, now_ts)
    result["signals"] = signals
    if now.hour >= REPORT_HOUR:
        result["reports"] = build_stuck_report(leads, by_lead, now, subdomain)
    if mode != "live":
        logger.info("[STAGE_SLA] shadow: %d signal, %d hisobot", len(signals), len(result["reports"]))
        return result

    if db is None or not hasattr(db, "claim_job_run"):
        from src.database import Database

        db = Database()

    async def _fresh(key: str) -> bool:
        return bool(await db.claim_job_run(key, day))

    # Signal har lid+tur+bosqichga kirish uchun BIR MARTA (kunlik takror spam boʻlmasin).
    fresh: List[Signal] = []
    for sig in signals:
        if sig.kind == "talk_task":
            continue
        if await db.claim_job_run(f"stage_sla:{sig.kind}:{sig.lead_id}:{sig.entered_ts}", "once"):
            fresh.append(sig)
    for sig in signals:
        if sig.kind != "talk_task" or result["tasks"] >= MAX_TASKS_PER_CYCLE:
            continue
        key = f"stage_sla:talk_task:{sig.lead_id}:{sig.entered_ts}"
        if not await db.claim_job_run(key, "once"):
            continue
        text = "Oisha SLA: 3 kundan beri suhbat bosqichida. Bugun keyingi qadamni belgilang yoki uchrashuvga oʻtkazing."
        if await amocrm.create_task(sig.lead_id, text, now_ts + 4 * HOUR):
            result["tasks"] += 1
        else:
            await db.release_job_run(key, "once")
    if auto_close_enabled():
        for sig in fresh:
            if sig.kind == "no_answer" and await _auto_close(amocrm, sig.lead_id):
                result["closed"] += 1
    leader_text = format_signals(fresh, subdomain)
    chat = _leader_chat()
    if leader_text and chat:
        await _send(bot, chat, leader_text)
        result["sent"] += 1
    for slug, text in result["reports"].items():
        if not await _fresh(f"stage_sla_report:{slug}"):
            continue
        await _send(bot, SALES_GROUP_ID, text, SELLER_TOPICS.get(slug))
        result["sent"] += 1
    return result
