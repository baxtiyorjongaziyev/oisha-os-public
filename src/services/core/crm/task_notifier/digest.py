"""Kunlik amoCRM vazifalar roʻyxati. Har vazifa bitta qisqa qator."""
from __future__ import annotations

import asyncio
import html
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from src.private_identity import real_text
from src.settings import settings
from src.time_utils import get_local_timezone
from src.services.core.crm.task_notifier.formatter import DEFAULT_SUBDOMAIN, STATUS_MAP
from src.services.core.crm.quiet_tag import is_quiet_lead
from src.services.core.crm.task_drills import TASK_PREFIX as SYSTEM_TASK_PREFIX, original_task

logger = logging.getLogger("AmoCRMTaskNotifier")

CLOSED_STATUS_IDS = frozenset({142, 143})
DIGEST_KEY_PREFIX = "amocrm_task_digest:"

TELEGRAM_LIMIT = 4096
MESSAGE_BUDGET = 3900          # header + ikki boʻlim + "+N" qatorlari uchun zaxira bilan
MAX_LINES_PER_SECTION = 25
TASK_TEXT_MAX = 90
LEAD_NAME_MAX = 40
LEAD_FETCH_CONCURRENCY = 4
EMPTY_RECHECK_SECONDS = 3600  # Boʻsh roʻyxatdan keyin qayta tekshirish oraligʻi
_STAGE_OVERRIDES = {87609510: "Saralanmagan"}  # STATUS_MAP dagi ruscha nom oʻrniga

# Jarayon ichidagi holat (notifier har siklda qayta yaratiladi, shuning uchun modul darajasida).
_SENT_DAYS: Set[str] = set()
_EMPTY_CHECKED_AT: Dict[str, float] = {}
# Kun boʻyicha yuborish urinishlari: noaniq xatoda (timeout) takror yuborish cheklanadi.
_SEND_ATTEMPTS: Dict[str, int] = {}
MAX_SEND_ATTEMPTS = 2
_DIGEST_LOCK: Optional[asyncio.Lock] = None


def get_task_alert_mode() -> str:
    """AMOCRM_TASK_ALERT_MODE: "digest" (default) yoki "instant"."""
    raw = getattr(settings, "AMOCRM_TASK_ALERT_MODE", None) or os.getenv("AMOCRM_TASK_ALERT_MODE") or "digest"
    mode = str(raw).strip().lower()
    return mode if mode in ("digest", "instant") else "digest"


def digest_key(day: str) -> str:
    return f"{DIGEST_KEY_PREFIX}{day}"


def get_digest_lock() -> asyncio.Lock:
    global _DIGEST_LOCK
    if _DIGEST_LOCK is None:
        _DIGEST_LOCK = asyncio.Lock()
    return _DIGEST_LOCK


def _reset_state_for_tests() -> None:
    global _DIGEST_LOCK
    _SENT_DAYS.clear()
    _EMPTY_CHECKED_AT.clear()
    _SEND_ATTEMPTS.clear()
    _DIGEST_LOCK = None


def _truncate(text: str, limit: int) -> str:
    """Bitta qatorga keltirib, xom matnni (escape dan OLDIN) qisqartiradi."""
    one_line = " ".join(str(text or "").split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1].rstrip() + "…"


def clean_task_text(text: Any) -> str:
    raw = " ".join(str(original_task({"text": text})["text"] or "").split())
    if raw.startswith(SYSTEM_TASK_PREFIX):
        raw = "🤖 " + raw[len(SYSTEM_TASK_PREFIX):].strip()
    return raw


def _entity(task: Dict[str, Any]) -> Tuple[str, Optional[int]]:
    etype = task.get("entity_type") or task.get("element_type") or "leads"
    if etype in ("leads", 2, "2"):
        etype = "leads"
    elif etype in ("contacts", 1, "1"):
        etype = "contacts"
    elif etype in ("companies", 3, "3"):
        etype = "companies"
    eid = task.get("entity_id") or task.get("element_id")
    try:
        eid = int(eid) if eid else None
    except (TypeError, ValueError):
        eid = None
    return str(etype), eid


_ENTITY_LABELS = {"leads": "Bitim #", "contacts": "Kontakt #", "companies": "Kompaniya #"}
_ENTITY_PATHS = {"leads": "leads", "contacts": "contacts", "companies": "companies"}


def _fmt_time(ts: float, with_date: bool) -> str:
    dt = datetime.fromtimestamp(ts, tz=get_local_timezone())
    return dt.strftime("%d.%m %H:%M" if with_date else "%H:%M")


def _task_line(task: Dict[str, Any], lead: Optional[Dict[str, Any]], subdomain: str, overdue: bool) -> str:
    etype, eid = _entity(task)
    parts: List[str] = [html.escape(_fmt_time(float(task["complete_till"]), with_date=overdue))]

    if eid:
        name = (lead or {}).get("name") or _ENTITY_LABELS.get(etype, "#") + f"{eid}"
        path = _ENTITY_PATHS.get(etype)
        if path:
            url = f"https://{subdomain}.amocrm.ru/{path}/detail/{eid}"
            parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(_truncate(name, LEAD_NAME_MAX))}</a>')
        else:
            parts.append(html.escape(_truncate(name, LEAD_NAME_MAX)))

    status_id = (lead or {}).get("status_id")
    status_name = _STAGE_OVERRIDES.get(status_id) or STATUS_MAP.get(status_id)
    if status_name:
        parts.append(html.escape(status_name))

    text = clean_task_text(task.get("text"))
    line = "• " + " · ".join(parts)
    return line + " — " + html.escape(_truncate(text, TASK_TEXT_MAX)) if text else line


def _task_hint(task, lead) -> str:
    action = clean_task_text(task.get("text"))
    if not lead or _entity(task)[0] != "leads" or "Amaliyot · " in action:
        return ""
    try:
        from src.services.core.academy_coach import crm_hint

        hint = "" if is_quiet_lead(lead) else crm_hint(lead, action)
        return " · " + html.escape(hint) if hint.startswith("Amaliyot · ") and len(hint) <= 155 else ""
    except Exception:
        logger.warning("[TASK_DIGEST] Academy hint unavailable, preserving original task")
        return ""


def _section(title: str, lines: List[str], budget: int) -> Tuple[List[str], int]:
    """Boʻlim qatorlarini limit va budjet ichida qaytaradi (qator butunligicha qoʻshiladi)."""
    out = [title]
    used = len(title) + 1
    for line in lines[:MAX_LINES_PER_SECTION]:
        if used + len(line) + 1 > budget:
            break
        out.append(line)
        used += len(line) + 1
    rest = len(lines) - (len(out) - 1)
    if rest > 0:
        more = f"… +{rest} ta yana"
        out.append(more)
        used += len(more) + 1
    return out, used


def format_task_digest(
    overdue: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
    today: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
    now_local: datetime,
    subdomain: str = DEFAULT_SUBDOMAIN,
) -> str:
    """Kunlik vazifalar xabari (HTML). Roʻyxatlar allaqachon saralangan boʻlishi kerak."""
    header = (
        f"📋 <b>Bugungi vazifalar — {now_local.strftime('%d.%m.%Y')}</b>\n"
        f"Muddati oʻtgan: {len(overdue)} ta · Bugun: {len(today)} ta"
    )
    blocks, visible, budget = [header], {}, MESSAGE_BUDGET - len(header)
    for title, pairs, late in (("\n⚠️ <b>Muddati oʻtgan</b>", overdue, True), ("\n🕘 <b>Bugun</b>", today, False)):
        if not pairs:
            continue
        lines = [_task_line(t, lead, subdomain, late) for t, lead in pairs]
        share = budget // 2 if late and today else budget
        out, used = _section(title, lines, share)
        for i, line in enumerate(out[1:]):
            if line.startswith("•"):
                visible[len(blocks) + i + 1] = pairs[i]
        blocks.extend(out)
        budget -= used
    # Faqat vazifalardan ortgan joyga butun tavsiyani qoʻshamiz.
    for index, pair in visible.items():
        hint = _task_hint(*pair)
        if hint and len(hint) <= budget:
            blocks[index] += hint
            budget -= len(hint)
    text = "\n".join(blocks)
    return text if len(text) <= TELEGRAM_LIMIT else header

# --------------------------------------------------------------------------- data

async def fetch_leads(amocrm: Any, lead_ids: Iterable[int], *, with_contacts: bool = False) -> Dict[int, Dict[str, Any]]:
    """Bitimlarni olish: avval batch (get_leads filter[id]), qolganini cheklangan parallel get_lead."""
    ids = sorted({int(i) for i in lead_ids if i})
    found: Dict[int, Dict[str, Any]] = {}
    if not ids or not amocrm:
        return found

    if hasattr(amocrm, "get_leads"):
        for start in range(0, len(ids), 250):
            chunk = ids[start:start + 250]
            try:
                batch = await amocrm.get_leads(limit=250, with_contacts=with_contacts, **{"filter[id][]": chunk})
            except Exception as e:
                logger.debug(f"[TASK_DIGEST] batch get_leads failed: {e}")
                batch = None
            if isinstance(batch, list):
                wanted = set(chunk)
                for lead in batch:
                    if not isinstance(lead, dict):
                        continue
                    try:
                        lid = int(lead.get("id") or 0)
                    except (TypeError, ValueError):
                        continue
                    if lid in wanted:
                        found[lid] = lead

    missing = [i for i in ids if i not in found]
    if missing and not with_contacts and hasattr(amocrm, "get_lead"):
        sem = asyncio.Semaphore(LEAD_FETCH_CONCURRENCY)

        async def _one(lead_id: int) -> None:
            async with sem:
                try:
                    lead = await amocrm.get_lead(lead_id)
                    if isinstance(lead, dict):
                        found[lead_id] = lead
                except Exception as e:
                    logger.debug(f"[TASK_DIGEST] get_lead {lead_id} failed: {e}")

        await asyncio.gather(*(_one(i) for i in missing))
    return found


async def _is_non_client(amocrm: Any, lead_id: int, lead: Optional[Dict[str, Any]]) -> bool:
    """Faqat arzon tekshiruv: maxfiylik, kesh, bitim nomi, teglar, kontakt nomlari.

    Izohlar (notes) uchun har bitimga alohida soʻrov yuborilmaydi: digest yuzlab
    vazifani bir martada koʻradi va amoCRM limitiga urilmasligi kerak.
    """
    try:
        from src.services.core.crm import non_client_filter as ncf

        if ncf.is_private_contact(lead_id=lead_id) or (lead and is_quiet_lead(lead)):
            return True
        if (cached := ncf._check_cache(f"lead_{lead_id}")) and cached[0]:
            return True
        if not lead:
            return False
        texts = [lead.get("name") or ""]
        embedded = lead.get("_embedded") or {}
        for tag in embedded.get("tags", []) or lead.get("tags", []) or []:
            texts.append(tag.get("name") if isinstance(tag, dict) else str(tag))
        for c in (embedded.get("contacts") or []) + (lead.get("contacts") or []):
            if isinstance(c, dict):
                if c.get("id") and ncf.is_private_contact(contact_id=c["id"]):
                    return True
                texts.append(c.get("name") or "")
        return any(ncf.is_text_marked_as_non_client(t or "")[0] for t in texts)
    except Exception as e:
        logger.debug(f"[TASK_DIGEST] non-client check failed for {lead_id}: {e}")
        return True


async def build_digest(amocrm: Any, tasks: List[Dict[str, Any]], now_local: datetime, subdomain: str) -> Tuple[Optional[str], Dict[str, int]]:
    """Vazifalardan digest matnini tuzadi. Roʻyxat boʻsh boʻlsa (None, stats)."""
    overdue, today, stats = await collect_digest_tasks(amocrm, tasks, now_local)
    if not overdue and not today:
        return None, stats
    return format_task_digest(overdue, today, now_local, subdomain), stats


# Har sotuvchining shaxsiy topicʼi (Sales guruhi, owner 2026-10-28).
SELLER_TOPICS: Dict[str, int] = {real_text("sigmona"): 2976, real_text("omeganzerin"): 120, real_text("tetamura"): 122}
SELLER_TOP_N = 10
SELLER_OVERDUE_DAYS = 7  # bundan eski "qarz" shaxsiy roʻyxatga kirmaydi


def _lead_price(pair: Tuple[Dict[str, Any], Optional[Dict[str, Any]]]) -> float:
    try:
        return float((pair[1] or {}).get("price") or 0)
    except (TypeError, ValueError):
        return 0.0


def _seller_slug(lead: Optional[Dict[str, Any]]) -> Optional[str]:
    if not lead:
        return None
    from src.services.call_analytics.sales_control import seller_slug

    # "Sotuvchi" maydoni asosiy manba, teg faqat maydon boʻsh boʻlganda.
    field_slug = seller_slug(lead)
    if field_slug in SELLER_TOPICS:
        return field_slug
    try:
        from src.services.core.crm.team_roster import get_lead_assigned_seller

        staff = get_lead_assigned_seller(lead)
    except Exception as e:
        logger.debug(f"[TASK_DIGEST] seller lookup failed: {e}")
        return None
    slug = (getattr(staff, "slug", "") or "").lower() if staff else ""
    return slug if slug in SELLER_TOPICS else None


def build_seller_digests(overdue, today, now_local: datetime, subdomain: str = DEFAULT_SUBDOMAIN) -> Dict[str, str]:
    return {slug: text for slug, (text, _pairs) in build_seller_digest_items(overdue, today, now_local, subdomain).items()}


def build_seller_digest_items(
    overdue: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
    today: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
    now_local: datetime,
    subdomain: str = DEFAULT_SUBDOMAIN,
    top_n: Optional[int] = SELLER_TOP_N,
) -> Dict[str, Tuple[str, list]]:
    """"Sotuvchi" maydoni yoki tegi boʻyicha sotuvchiga tegishli eng muhim vazifalar: slug -> HTML matn.

    Muhimlik: bugungi va yaqinda (SELLER_OVERDUE_DAYS) kechikkan vazifalar, bitim summasi
    boʻyicha kamayish tartibida, eng koʻpi ``top_n`` ta (None: hammasi).
    """
    cutoff = now_local.timestamp() - SELLER_OVERDUE_DAYS * 86400
    groups: Dict[str, Dict[str, list]] = {}
    for kind, pairs in (("overdue", overdue), ("today", today)):
        for pair in pairs:
            if kind == "overdue" and float(pair[0]["complete_till"]) < cutoff:
                continue
            slug = _seller_slug(pair[1])
            if slug:
                groups.setdefault(slug, {"overdue": [], "today": []})[kind].append(pair)

    out: Dict[str, Tuple[str, list]] = {}
    for slug, g in groups.items():
        ranked = sorted(
            [("overdue", p) for p in g["overdue"]] + [("today", p) for p in g["today"]],
            key=lambda kp: _lead_price(kp[1]),
            reverse=True,
        )[:top_n]
        od = sorted((p for k, p in ranked if k == "overdue"), key=lambda p: float(p[0]["complete_till"]), reverse=True)
        td = sorted((p for k, p in ranked if k == "today"), key=lambda p: float(p[0]["complete_till"]))
        text = format_task_digest(od, td, now_local, subdomain)
        title = "🎯 <b>Eng muhim vazifalaringiz" if top_n else "🎯 <b>Sizning vazifalaringiz"
        out[slug] = (text.replace("📋 <b>Bugungi vazifalar", title, 1), od + td)
    return out


async def collect_digest_tasks(
    amocrm: Any, tasks: List[Dict[str, Any]], now_local: datetime
) -> Tuple[list, list, Dict[str, int]]:
    """Filtrlangan va saralangan (overdue, today, stats)."""
    stats = {"total_open": len(tasks), "overdue": 0, "today": 0, "skipped": 0}
    now_ts = now_local.timestamp()
    end_of_day = (now_local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    candidates: List[Dict[str, Any]] = []
    for task in tasks:
        try:
            ct = float(task.get("complete_till") or 0)
        except (TypeError, ValueError):
            ct = 0
        etype, eid = _entity(task)
        if not ct or ct >= end_of_day or (not task.get("text") and not eid):
            stats["skipped"] += 1
            continue
        candidates.append(task)

    lead_ids = [eid for t in candidates for etype, eid in [_entity(t)] if etype == "leads" and eid]
    leads = await fetch_leads(amocrm, lead_ids, with_contacts=True)
    if missing := set(lead_ids).difference(leads):
        fallback = await fetch_leads(amocrm, missing)
        leads.update({k: dict(v, _skip_drill=True) for k, v in fallback.items()})
    sem = asyncio.Semaphore(LEAD_FETCH_CONCURRENCY)
    async def _keep(task: Dict[str, Any]) -> bool:
        etype, eid = _entity(task)
        if etype != "leads" or not eid:
            return True
        lead = leads.get(eid)
        if lead and lead.get("status_id") in CLOSED_STATUS_IDS:
            return False
        async with sem:
            return not await _is_non_client(amocrm, eid, lead)

    keep_flags = await asyncio.gather(*(_keep(t) for t in candidates))

    overdue, today = [], []
    for task, keep in zip(candidates, keep_flags):
        if not keep:
            stats["skipped"] += 1
            continue
        _etype, eid = _entity(task)
        pair = (task, leads.get(eid) if _etype == "leads" and eid else None)
        (overdue if float(task["complete_till"]) < now_ts else today).append(pair)

    # Muddati oʻtgan: eng yangisi birinchi (eski "qarz" yangi kechikkanlarni yashirmasin); bugun: vaqt boʻyicha.
    overdue.sort(key=lambda p: float(p[0]["complete_till"]), reverse=True)
    today.sort(key=lambda p: float(p[0]["complete_till"]))
    stats["overdue"], stats["today"] = len(overdue), len(today)
    return overdue, today, stats
