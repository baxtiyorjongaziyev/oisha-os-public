"""Sotuvchi "Eng muhim vazifalaringiz" xabariga javob yozsa — javobni amoCRMʼga yetkazish.

Oqim: digest yuborilganda xabar ID -> vazifalar roʻyxati saqlanadi. Menejer shu xabarga
reply qilsa, LLM har qatorni roʻyxatdagi lidga moslaydi va natijani aniqlaydi. Har lid
uchun amoCRMʼga izoh yoziladi va vazifa suriladi yoki yopiladi. Lid bosqichi avtomatik
oʻzgartirilmaydi: rad etganlar faqat "yopishga tayyor" deb koʻrsatiladi.
"""
from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("AmoCRMTaskReplyFollowup")

STATE_PREFIX = "amocrm_seller_digest_msg:"
OUTCOMES = ("no_answer", "in_progress", "later", "rejected", "done")
_DEFAULT_SHIFT_DAYS = {"no_answer": 1, "in_progress": 2, "later": 7}
_OUTCOME_LABELS = {
    "no_answer": "Telefonni koʻtarmadi",
    "in_progress": "Jarayonda",
    "later": "Keyinroq",
    "rejected": "Rad etdi / toʻxtatdi",
    "done": "Bajarildi",
}
_JSON_RE = re.compile(r"\[.*\]", re.DOTALL)


def state_key(chat_id: int, message_id: int) -> str:
    return f"{STATE_PREFIX}{int(chat_id)}:{int(message_id)}"


def digest_items(pairs: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]]) -> List[Dict[str, Any]]:
    """Digestdagi (task, lead) juftlarini saqlash uchun ixcham roʻyxatga aylantiradi."""
    items = []
    from src.services.core.crm.task_notifier.digest import _entity
    from src.services.core.crm.task_drills import original_task

    for task, lead in pairs:
        etype, eid = _entity(task)
        if etype != "leads" or not eid or not task.get("id"):
            continue
        items.append({
            "task_id": int(task["id"]),
            "lead_id": int(eid),
            "lead_name": str((lead or {}).get("name") or "")[:80],
            "task_text": str(original_task(task).get("text") or "")[:120],
        })
    return items


async def remember_digest(db: Any, chat_id: int, message_id: int, slug: str, items: List[Dict[str, Any]]) -> None:
    if not (db and hasattr(db, "set_state") and message_id and items):
        return
    try:
        await db.set_state(state_key(chat_id, message_id), {"slug": slug, "items": items})
    except Exception as e:
        logger.warning(f"[TASK_REPLY] remember failed: {e}")


async def load_digest(db: Any, chat_id: int, message_id: int) -> Optional[Dict[str, Any]]:
    if not (db and hasattr(db, "get_state")):
        return None
    try:
        data = await db.get_state(state_key(chat_id, message_id))
    except Exception as e:
        logger.warning(f"[TASK_REPLY] load failed: {e}")
        return None
    return data if isinstance(data, dict) and data.get("items") else None


_SYSTEM = (
    "Sen CRM yordamchisisan. Sotuv menejeri vazifalar roʻyxatiga javob yozdi. "
    "Javobdagi har bir fikrni roʻyxatdagi bitta lidga mosla (ism, kompaniya, mahsulot boʻyicha). "
    "Faqat JSON massiv qaytar, boshqa matn yozma. Har element: "
    '{"lead_id": int|null, "outcome": "no_answer|in_progress|later|rejected|done", '
    '"note": "qisqa oʻzbekcha izoh", "due_date": "YYYY-MM-DD"|null, "line": "javobdagi asl qator"}. '
    "no_answer = telefon koʻtarmadi/javob yoʻq; in_progress = jarayon ketyapti; "
    "later = mijoz keyinroq dedi (sanani taxmin qil, masalan 'dekabrdan keyin' = keyingi oyning 5-sanasi); "
    "rejected = rad etdi, fikri oʻzgarmadi, ishni toʻxtatdi; done = vazifa bajarildi. "
    "Agar bitta qator bir nechta lidga tegishli boʻlsa (masalan 'koʻtarmadilar'), har lid uchun alohida element yoz. "
    "Lidni aniq topa olmasang lead_id = null qoʻy, taxmin qilma."
)


def _build_prompt(reply_text: str, items: List[Dict[str, Any]], today: str) -> str:
    rows = "\n".join(f"- lead_id={i['lead_id']}: {i['lead_name']} | vazifa: {i['task_text']}" for i in items)
    return f"Bugun: {today}\n\nVazifalar roʻyxati:\n{rows}\n\nMenejer javobi:\n{reply_text}"


def parse_outcomes(raw: str, items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """LLM javobini tekshiradi: (moslangan natijalar, moslanmagan qatorlar)."""
    m = _JSON_RE.search(raw or "")
    try:
        data = json.loads(m.group(0)) if m else []
    except (ValueError, TypeError):
        data = []
    known = {i["lead_id"] for i in items}
    matched: Dict[int, Dict[str, Any]] = {}
    unmatched: List[str] = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            lid = int(row.get("lead_id")) if row.get("lead_id") is not None else None
        except (TypeError, ValueError):
            lid = None
        outcome = str(row.get("outcome") or "")
        if lid not in known or outcome not in OUTCOMES:
            line = str(row.get("line") or row.get("note") or "").strip()
            if line:
                unmatched.append(line[:120])
            continue
        matched.setdefault(lid, {
            "lead_id": lid,
            "outcome": outcome,
            "note": str(row.get("note") or row.get("line") or "").strip()[:500],
            "due_date": row.get("due_date"),
        })
    return list(matched.values()), unmatched


def _due_ts(outcome: Dict[str, Any], now_local: datetime) -> int:
    """Yangi muddat: berilgan sana yoki standart siljish, ish vaqti 10:00."""
    base = None
    raw = outcome.get("due_date")
    if raw:
        try:
            parsed = datetime.strptime(str(raw)[:10], "%Y-%m-%d")
            if parsed.date() > now_local.date():
                base = now_local.replace(year=parsed.year, month=parsed.month, day=parsed.day)
        except ValueError:
            base = None
    if base is None:
        base = now_local + timedelta(days=_DEFAULT_SHIFT_DAYS.get(outcome["outcome"], 1))
    return int(base.replace(hour=10, minute=0, second=0, microsecond=0).timestamp())


async def analyze_reply(reply_text: str, items: List[Dict[str, Any]], now_local: datetime, router: Any = None):
    if router is None:
        from src.services.utils.free_ai_router import get_free_ai_router

        router = get_free_ai_router()
    res = await router.generate_text(
        _build_prompt(reply_text, items, now_local.strftime("%Y-%m-%d")),
        system=_SYSTEM, max_tokens=1500, temperature=0.0,
    )
    return parse_outcomes(getattr(res, "text", "") or "", items)


async def _record_note(amocrm, card_db, item, note):
    """The same seller may retry a failed task update through the other card."""
    if card_db is None:
        return await amocrm.add_lead_note_async(item["lead_id"], note)
    from hashlib import sha256

    key = f"seller_card_note:{item['task_id']}:{item['card_due']}"
    fingerprint = sha256(note.encode()).hexdigest()
    if await card_db.get_state(key) == fingerprint:
        return True
    saved = await amocrm.add_lead_note_async(item["lead_id"], note)
    if saved:
        await card_db.set_state(key, fingerprint)
    return saved


async def apply_outcomes(
    amocrm: Any, outcomes: List[Dict[str, Any]], items: List[Dict[str, Any]], actor: str, now_local: datetime,
    *, card_db: Any = None,
) -> Dict[str, List[str]]:
    """Izoh + vazifani surish/yopish. Bosqich oʻzgartirilmaydi."""
    by_lead: Dict[int, List[Dict[str, Any]]] = {}
    for i in items:
        by_lead.setdefault(i["lead_id"], []).append(i)
    report: Dict[str, list] = {"updated": [], "to_close": [], "failed": [], "ok_ids": []}
    for o in outcomes:
        tasks = by_lead[o["lead_id"]]
        name = tasks[0]["lead_name"] or f"#{o['lead_id']}"
        note = f"📝 {actor} javobi ({_OUTCOME_LABELS[o['outcome']]}): {o['note']}"
        ok_note = await _record_note(amocrm, card_db, tasks[0], note)
        ok_task = True
        for idx, item in enumerate(tasks):
            # Bir lidda bir nechta vazifa: birinchisi suriladi, takrorlari yopiladi.
            if o["outcome"] in ("rejected", "done") or idx > 0:
                res = o["note"][:200] or _OUTCOME_LABELS[o["outcome"]]
                ok = await amocrm.update_task_async(item["task_id"], is_completed=True, result_text=res)
            else:
                ok = await amocrm.update_task_async(item["task_id"], complete_till=_due_ts(o, now_local))
            ok_task = ok_task and ok
        if not (ok_note and ok_task):
            report["failed"].append(name)
            continue
        report["ok_ids"].append(o["lead_id"])
        if o["outcome"] == "rejected":
            report["to_close"].append(name)
        else:
            report["updated"].append(name)
    return report


def format_summary(report: Dict[str, List[str]], unmatched: List[str], missing: List[str]) -> str:
    esc = html.escape
    lines = [f"✅ amoCRMʼga yozildi: {len(report['updated']) + len(report['to_close'])} ta lid."]
    if report["to_close"]:
        lines.append("🔻 Rad etgan, vazifa yopildi. Lidni «Yoʻqotilgan»ga oʻtkazish kerakmi: "
                     + ", ".join(esc(n) for n in report["to_close"]))
    if report["failed"]:
        lines.append("⚠️ Yozib boʻlmadi: " + ", ".join(esc(n) for n in report["failed"]))
    if unmatched:
        lines.append("❓ Qaysi lidligini topolmadim (lid ssilkasi bilan qayta yozing):\n"
                     + "\n".join(f"• {esc(u)}" for u in unmatched))
    if missing:
        lines.append("⏳ Javob yozilmagan: " + ", ".join(esc(n) for n in missing))
    return "\n".join(lines)


def missing_leads(items: List[Dict[str, Any]], outcomes: List[Dict[str, Any]]) -> List[str]:
    done = {o["lead_id"] for o in outcomes}
    seen, out = set(), []
    for i in items:
        if i["lead_id"] not in done and i["lead_id"] not in seen:
            seen.add(i["lead_id"])
            out.append(i["lead_name"] or f"#{i['lead_id']}")
    return out
