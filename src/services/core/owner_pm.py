"""Read-only project manager. The model selects advice, never facts or recipients."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re

from src.services.core.airtable.pm_board import Project, load_board
from src.services.core.tool_registry import ToolResult
from src.services.utils.free_ai_router import get_free_ai_router

log = logging.getLogger(__name__)
SIZE = 5
HELP = (
    "<b>PM · loyihalar</b>\n"
    "/pm — birinchi navbatdagi ishlar\n"
    "/pm bugun · /pm ertaga · /pm kechikkan\n"
    "/pm tasdiq — fikr yoki tasdiq kutilayotgan ishlar\n"
    "/pm muddatsiz · /pm masulsiz · /pm tekshir\n"
    "/pm izla nom — loyiha, ID yoki PM boʻyicha barcha kartalardan qidirish\n"
    "/pm keyingi 2 — navbatdagi beshta karta\n"
    "Faqat tahlil qilaman. Kartalarni oʻzgartirmayman va jamoaga xabar yubormayman."
)
ADVICE = {
    "owner": "Bitta masʼulni belgilang va undan topshirish rejasini oling.",
    "review": "Loyihaning amaldagi bosqichini PM bilan aniqlashtiring.",
    "date": "Masʼul bilan topshirish sanasini kelishib, kartaga kiriting.",
    "delay": "Kechikish sababini va yangi topshirish vaqtini PMdan oling.",
    "today": "Bugun topshiriladigan fayl va aniq vaqtni tasdiqlating.",
    "feedback": "Mijozning fikri qaysi variant boʻyicha kerakligini va javob muddatini aniqlang.",
    "approval": "Qarorni kim berishini va tasdiq qachon olinishini aniqlang.",
    "brief": "Brifdagi ochiq savollarni jamlab, ish hajmini kelishing.",
    "handoff": "Yakuniy fayllar roʻyxati va qabul tasdigʻini tekshiring.",
    "proof": "Oraliq natijani koʻrib, navbatdagi topshirish vaqtini kelishing.",
    "step": "Kartadagi keyingi qadamning bajarilganini dalil bilan tekshiring.",
    "plan": "Keyingi natija, ijrochi va nazorat sanasini kartaga kiriting.",
}


def _norm(value: str) -> str:
    return re.sub(r"[\u0027ʻʼ‘’\x60]", "", value.casefold()).strip(" ?!.,\n\t")


def _query(value: str) -> tuple[str, int]:
    q = _norm(value)
    page = re.fullmatch(r"(.+)\s+bet\s+([1-9]\d{0,3})", q)
    number = int(page[2]) if page else 1
    q = page[1] if page else q
    if q.startswith("izla "):
        return q, number
    if m := re.fullmatch(r"(kechikkan|bugun|ertaga|tasdiq|muddatsiz|masulsiz|tekshir|keyingi) ([1-9]\d{0,3})", q):
        return m[1], int(m[2])
    if "loyiha" in q:
        if "otgan" in q.split() or "kechik" in q:
            return "kechikkan", number
        for marker, key in (("masulsiz", "masulsiz"), ("fikr", "tasdiq"),
                            ("muddatsiz", "muddatsiz"), ("tasdiq", "tasdiq"), ("bugun", "bugun"),
                            ("ertaga", "ertaga"), ("loyihalar", "keyingi")):
            if marker in q:
                return key, number
    return q or "keyingi", number


def _select(cards: list[Project], key: str) -> tuple[str, list[Project]]:
    active = [card for card in cards if card.state == "active"]
    filters = {
        "keyingi": ("Ustuvor ishlar", lambda c: True),
        "bugun": ("Muddati bugun", lambda c: c.days == 0),
        "ertaga": ("Muddati ertaga", lambda c: c.days == 1),
        "kechikkan": ("Muddati oʻtgan", lambda c: c.days is not None and c.days < 0),
        "masulsiz": ("PM tayinlanmagan", lambda c: not c.assigned),
        "muddatsiz": ("Muddat yoʻq", lambda c: c.days is None),
        "tasdiq": ("Mijoz fikri yoki tasdiq", lambda c: c.feedback),
    }
    if key == "tekshir":
        return "Bosqichni tekshiring", [c for c in cards if c.state == "review"]
    if key in filters:
        title, accept = filters[key]
        return title, [c for c in active if accept(c)]
    needle = key.removeprefix("izla ").strip()
    matches = [c for c in cards if needle in _norm(c.title) or c.assigned and needle in _norm(c.manager)]
    return "Qidiruv · barcha bosqichlar", matches


def _options(c: Project) -> list[str]:
    if c.state != "active":
        return ["review"] if c.state == "review" else []
    if not c.assigned:
        return ["owner"]
    actions = []
    if c.days is None:
        actions.append("date")
    elif c.days < 0:
        actions.append("delay")
    elif c.days == 0:
        actions.append("today")
    if c.pending:
        actions.append("approval")
    elif c.feedback:
        actions.append("feedback")
    elif "brief" in c.stage.casefold():
        actions.append("brief")
    elif re.search("final|yakun|topshirish", c.stage.casefold()):
        actions.append("handoff")
    else:
        actions.append("proof")
    actions.append("step" if c.step else "plan")
    return actions


async def _plan(cards: list[Project]) -> dict[str, str]:
    # Only anonymous signals leave the service. Avoid sending even the search query.
    signals = {
        str(i): {"days_left": c.days, "urgent": c.urgent, "actions": _options(c)}
        for i, c in enumerate(cards, 1) if len(_options(c)) > 1
    }
    if not signals:
        return {}
    try:
        response = await asyncio.wait_for(get_free_ai_router().generate_text(
            json.dumps(signals),
            system=(
                "You are a project manager. Choose the single most useful next action for each project "
                "to unblock delivery. Negative days_left means overdue, null means no date. Prioritize "
                "dependencies, approvals, imminent handoffs and urgent delays over routine planning. "
                "Return only a JSON object mapping each input key to one of its allowed action keys. "
                "Action meanings: " + json.dumps(ADVICE, ensure_ascii=False)
            ),
            temperature=0, max_tokens=180, timeout_seconds=14,
        ), timeout=16)
        choices = json.loads(response.text)
        if isinstance(choices, dict):
            return {k: v for k, v in choices.items() if k in signals and v in signals[k]["actions"]}
    except Exception as exc:
        log.warning("[PM] advice unavailable (%s)", type(exc).__name__)
    return {}


def _short(value: str, limit: int) -> str:
    text = " ".join(value.split())
    return html.escape(text if len(text) <= limit else text[:limit - 1] + "…", quote=False)


def _card(i: int, c: Project, choice: str | None) -> str:
    due = c.due.strftime("%d.%m.%Y") if c.due else "muddat yoʻq"
    if c.state == "active" and c.days is not None:
        if c.days < 0:
            due += f" · {-c.days} kun kechikkan"
        elif c.days in (0, 1):
            due += " · " + ("bugun" if not c.days else "ertaga")
    lines = [
        f'{i}. <a href="{c.url}">{_short(c.title, 64)}</a>' + (" 🔴" if c.urgent else ""),
        f"PM · {_short(c.manager, 45)} · {_short(c.stage, 64)}",
        due,
    ]
    if c.pending:
        lines.append("Tasdiq · " + _short(c.pending, 90))
    if c.step:
        lines.append("Kartada · " + _short(c.step, 100))
    if actions := _options(c):
        lines.append(("AI tavsiyasi · " if choice else "Tavsiya · ") + ADVICE[choice or actions[0]])
    return "\n".join(lines)


async def _report(now, cards: list[Project], query: str) -> str:
    key, page = _query(query)
    title, selected = _select(cards, key)
    active = [c for c in cards if c.state == "active"]
    start = (page - 1) * SIZE
    shown = selected[start:start + SIZE]
    heading = (
        f"<b>PM · {title}</b>\nAirtable · {now:%d.%m.%Y %H:%M} · Toshkent\n"
        f"Faol {len(active)} · kechikkan {sum(c.days is not None and c.days < 0 for c in active)}"
        f" · bugun {sum(c.days == 0 for c in active)}\n"
        f"muddatsiz {sum(c.days is None for c in active)} · PMsiz {sum(not c.assigned for c in active)}"
        f" · tekshirish kerak {sum(c.state == 'review' for c in cards)}"
    )
    if not shown:
        return heading + "\n\nBu sahifada loyiha topilmadi. /pm yordam"
    advice = await _plan(shown)
    blocks = [_card(i, c, advice.get(str(i))) for i, c in enumerate(shown, 1)]
    more = ""
    if start + len(shown) < len(selected):
        suffix = f"{key} {page + 1}" if title != "Qidiruv · barcha bosqichlar" else f"{key} bet {page + 1}"
        more = f" · <code>/pm {html.escape(suffix)}</code>"
    footer = f"{start + 1}–{start + len(shown)} / {len(selected)}{more}\n/pm tekshir · /pm yordam"
    return "\n\n".join([heading, *blocks, footer])


async def run(query: str) -> ToolResult:
    if _norm(query) in {"yordam", "help", "izla"} or len(query) > 100:
        return ToolResult("owner_pm", True, raw={"text": HELP})
    try:
        now, cards = await load_board()
    except Exception as exc:
        log.warning("[PM] board unavailable (%s)", type(exc).__name__)
        return ToolResult("owner_pm", False, status="source_unavailable", raw={
            "text": "Airtable maʼlumotlarini toʻliq ololmadim. Birozdan keyin /pm ni qayta yuboring."
        })
    return ToolResult("owner_pm", True, metadata={"observed_at": now.isoformat()},
                      raw={"text": await _report(now, cards, query)})
