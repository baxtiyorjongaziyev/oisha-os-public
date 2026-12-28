"""Bind a posted income to the exact Telegram card approved by finance."""
from __future__ import annotations

import asyncio
import re
from datetime import date
from typing import Any

from src.schedulers.moliya.helpers import select_name
from src.services.core.crm.team_roster import get_active_staff
from src.services.core.finance import (
    payment_card,
    payment_confirm,
    payment_record,
    project_match,
)
from src.services.core.finance import project_intake as intake
from src.services.core.finance.receipts import flow
from src.settings import settings

_LINK = re.compile(r"\nManba: (https://t\.me/c/([1-9]\d{0,15})/([1-9]\d{0,10}))\Z")
_SELLER = re.compile(r"^[^\w\n]*sotuvchi[ \t]*:[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)
_TRANSIT = "Bizniki emas (boj / reklama)"


def _seller(label: str) -> str | None:
    # Only a unique, exact active seller name, verified alias or Telegram handle.
    query = project_match.normalize(label)
    if not query:
        return None
    matches = set()
    for member in get_active_staff(roles=["seller"]):
        if not member.active or member.role != "seller":
            continue
        names = [member.name, member.name.partition(" ")[0], member.tg_username, *member.aliases]
        if query in {project_match.normalize(n or "") for n in names}:
            matches.add(member.airtable_record_id)
    return next(iter(matches)) if len(matches) == 1 else None


def usable(fields: dict) -> bool:
    amount = fields.get("Summa")
    return (type(amount) in (float, int) and 0 < amount < 2 ** 53
            and select_name(fields.get("Valyuta")) in {"UZS", "USD"}
            and (fields.get(_TRANSIT) or 0) < amount)


async def clarification(text: str, fields: dict) -> intake.Draft | None:
    parts = [s.strip() for s in text.split("|")]
    if len(parts) != 4 or parts[0].casefold() != "yangi" or not usable(fields):
        return None
    seller = await asyncio.to_thread(_seller, parts[3])
    if not seller or fields.get("Sotuvchi") not in (None, [], [seller]):
        return None
    return intake.make(parts[1], parts[2], seller)


async def _snapshot(db: Any, note: str, group: int, tx: str) -> tuple[dict, str] | None:
    link = _LINK.search(note)
    if not link or note.count("Manba: https://t.me/c/") != 1:
        return None
    chat, mid = int("-100" + link[2]), int(link[3])
    if chat == group:
        key, slot, body = flow.state_key(chat, mid), "draft", "caption"
    elif chat == getattr(settings, "CRM_SALES_REPORT_GROUP_ID", None):
        key, slot, body = payment_confirm.state_key(chat, mid), "request", "text"
    else:
        return None
    state = await payment_confirm.load_request(db, key)
    if not state or state.get("status") != "done" or state.get("record_id") != tx:
        return None
    data = state.get(slot) or {}
    if not state.get("by") or (slot == "draft" and data.get("kind") != "Kirim"):
        return None
    text = (data.get(body) or "").strip()
    # This is Telegram content captured by the two approval handlers, including
    # album captions. Never trust a pasted t.me link or the ledger note alone.
    if not text or not note.startswith(text + "\n\n🤖 AI agent (Oisha) "):
        return None
    if not note[len(text):].strip().splitlines()[0].endswith(f". Tasdiqladi: {state['by']}."):
        return None
    return data, text


def _single_card(text: str, data: dict) -> bool:
    # The payment parser accepts broad labels and keeps the last value. A second
    # label outside the intake vocabulary must not silently change the project.
    labels = [project_match.normalize(line.partition(":")[0]) for line in text.splitlines() if ":" in line]
    if sum("mijoz" in k or "loyiha" in k for k in labels) != 1:
        return False
    for token in ("sotuvchi", "summa", "sana", "xizmat"):
        if sum(token in k for k in labels) > 1:
            return False
    if any("turi" in k and k not in {"tolov turi", "tölov turi", "xizmat turi"} for k in labels):
        return False
    if any("xizmat" in k and k not in {"xizmat", "xizmat turi"} for k in labels):
        return False
    return [s.strip() for s in _SELLER.findall(text)] == [data.get("seller")]


def _consistent(fields: dict, data: dict, text: str) -> bool:
    if data.get("category_fixed") or data.get("service") is None or data.get("notes"):
        return False
    if data.get("date") != fields.get("Sana") or data.get("amount") != fields.get("Summa"):
        return False
    currency = select_name(fields.get("Valyuta"))
    if data.get("currency") != currency or fields.get("Kategoriya") != (data.get("category") or [])[1:]:
        return False
    parsed = payment_card.parse_request(text, date.fromisoformat(data["date"]))
    if any(data.get(k) != parsed[k] for k in ("client", "service", "seller")):
        return False
    if parsed["amount"] and (parsed["amount"] != data["amount"] or parsed["currency"] != currency):
        return False
    if parsed["date"] and parsed["date"] != data["date"]:
        return False
    title = " ".join(f"{parsed['client'] or ''} {parsed['service']}".split())
    return fields.get("Tranzaksiya") == f"🤖 Kirim - {title}"


async def approved(row: dict, db: Any, group: int) -> intake.Draft | None:
    fields = row["fields"]
    if not usable(fields) or select_name(fields.get("AI belgisi")) != payment_record.AI_ADDED:
        return None
    evidence = await _snapshot(db, str(fields.get("Izoh") or "").strip(), group, row["id"])
    if not evidence:
        return None
    data, text = evidence
    if not _single_card(text, data) or not _consistent(fields, data, text):
        return None
    seller = await asyncio.to_thread(_seller, data.get("seller") or "")
    if not seller or fields.get("Sotuvchi") not in (None, [], [seller]):
        return None
    draft = intake.from_card(text, seller)
    if draft and intake.make(data.get("client"), draft.service, seller) == draft:
        return draft
    return None
