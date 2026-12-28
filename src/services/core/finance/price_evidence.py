"""Read only approved Telegram groups through the running userbot, never a new session."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.services.core.crm.team_roster import get_active_staff
from src.services.core.finance import price_store as store
from src.services.core.finance import project_match
from src.services.core.finance.price_terms import parse_total, split_declaration
from src.services.core.project_notifications import project_destination
from src.settings import settings
from src.time_utils import get_local_timezone

logger = logging.getLogger(__name__)
_LIMIT = 1200
_CODE = re.compile(r"\bprj-\d+\b", re.IGNORECASE)
_REVISION = re.compile(r"\b(?:bekor|adash|tuzat|o[ʻʼ’‘\x27]?zgar|xato|отмен|ошиб|cancel|correct)", re.IGNORECASE)
_TITLE = re.compile(r"^(?:loyiha(?: nomi)?|mijoz */ *loyiha|project|проект)\s*:\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Evidence:
    chat: int
    message: int
    author: int
    when: datetime
    text: str
    project: str = ""
    reply_to: int | None = None


class History(list[Evidence]):
    def __init__(self) -> None:
        super().__init__()
        self.unavailable: set[str] = set()


def _groups(finance: int) -> set[int]:
    sales = getattr(settings, "CRM_SALES_REPORT_GROUP_ID", None)
    groups = {finance}
    if sales and sales < 0:
        groups.add(sales)
    try:
        groups.add(project_destination()[0])
    except ValueError:
        logger.info("[PROJECT-PRICE] no internal project group")
    return groups


def _routes() -> dict:
    # Same private, manually verified mapping as scripts/project_sla.py.
    path = Path.home() / ".local/state/oisha-sla/routing.json"
    if not path.is_file():
        return {}
    routes = json.loads(path.read_text(encoding="utf-8"))["ROUTES"]
    if not isinstance(routes, dict):
        raise TypeError("Invalid project routes")
    return routes


def _authors(officer: int) -> dict[int, str]:
    # Empty value denotes a cross-project role. Sellers are scoped by Airtable ID.
    people = {int(p.tg_user_id): p.airtable_record_id for p in get_active_staff()
              if p.active and p.role == "seller" and p.tg_user_id and p.airtable_record_id}
    for user in (officer, getattr(settings, "OWNER_ID", None)):
        if user and user > 0:
            people[user] = ""
    return people


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=get_local_timezone())
    return value.astimezone(UTC)


async def _history(client: Any, chat: int, authors: dict, since: datetime, project: str = "") -> list[Evidence]:
    records = []
    count = 0
    async for msg in client.iter_messages(chat, limit=_LIMIT + 1):
        if _utc(msg.date) < since:
            break
        count += 1
        if count > _LIMIT:
            raise ValueError("Telegram evidence window incomplete")
        if msg.sender_id not in authors or getattr(msg, "fwd_from", None) or getattr(msg, "via_bot_id", None):
            continue
        text = msg.raw_text or ""
        reply = getattr(msg, "reply_to_msg_id", None)
        # An unlabelled rejection (including a plain "no") is evidence about
        # its parent. Keep replies even when they contain no amount or text.
        if reply or (text and (split_declaration(text) or _REVISION.search(text))):
            records.append(Evidence(chat, msg.id, msg.sender_id, _utc(msg.date), text, project, reply))
    return records


async def telegram(rows: list[dict], now: datetime, group: int, officer: int) -> tuple[dict, list[Evidence]]:
    from src.services.core.crm.tg_amo_bridge.accounts import OWNER

    client = OWNER.get_client()
    if client is None:
        raise RuntimeError("Telegram unavailable")
    authors = await asyncio.to_thread(_authors, officer)
    groups = _groups(group)
    since = _utc(now) - timedelta(days=7)
    records = History()
    for chat in sorted(groups):
        records.extend(await _history(client, chat, authors, since))
    routes = await asyncio.to_thread(_routes)
    for row in rows:
        route = routes.get(row["id"])
        if not route:
            continue
        chat, title, project = route
        if not isinstance(chat, int) or chat >= 0 or chat in groups or project != row["fields"][store.NAME]:
            continue
        if sum(1 for r in routes.values() if r[0] == chat) != 1:
            continue
        try:
            entity = await client.get_entity(chat)
            if not title or getattr(entity, "title", "") != title or getattr(entity, "broadcast", False):
                continue
            records.extend(await _history(client, chat, authors, since, row["id"]))
        except Exception as exc:  # noqa: BLE001 - isolate Telegram errors per private route
            # One unreachable route must block this record only.
            logger.warning("[PROJECT-PRICE] project history failed: %s", type(exc).__name__)
            records.unavailable.add(row["id"])
    return authors, records


def _identity(prefix: str) -> str:
    value = re.sub(r"[\x27\x60‘’ʻʼ]", "ʻ", prefix).strip(" \n.:;—–-,·|#📋📌💰💵💼👤📝")
    value = _TITLE.sub("", value)
    return " ".join(value.split()).casefold().replace("—", "-").replace("–", "-")


def _matches(prefix: str, row: dict, catalogue: list[dict], routed: bool) -> bool:
    fields = row["fields"]
    code = fields[store.CODE].casefold()
    names = [_identity(str(p["fields"].get(store.NAME) or "")) for p in catalogue]
    title = _identity(fields[store.NAME])
    value = _identity(prefix)
    if not value:
        return routed and not prefix.strip()
    codes = _CODE.findall(value)
    if codes:
        return codes == [code] and _identity(value.replace(code, "")) in ("", title)
    if names.count(title) != 1:
        return False
    if title and value == title:
        return True
    # Structured client + service is useful even when the title uses an alias.
    lines = [line.strip() for line in prefix.splitlines() if line.strip()]
    if len(lines) != 2:
        return False
    service = re.fullmatch(r"[^\w]*xizmat(?: turi)?\s*:\s*(.+)", lines[1], re.IGNORECASE)
    if not service or not _TITLE.match(lines[0].lstrip("👤 ")):
        return False
    request = {"client": _identity(lines[0]), "service": service[1]}
    return bool(project_match._requested(request)) and project_match.choose(request, catalogue) == row["id"]


def _refers(text: str, row: dict) -> bool:
    fields = row["fields"]
    if fields[store.CODE].casefold() in _CODE.findall(text.casefold()):
        return True
    return _identity(fields[store.NAME]) in _identity(text)


def select(row: dict, catalogue: list[dict], authors: dict, messages: list[Evidence]) -> tuple[int, str, Evidence] | None:
    """A conflicting or unclear declaration for the same project vetoes automatic writes."""
    if isinstance(messages, History) and row["id"] in messages.unavailable:
        return None
    fields = row["fields"]
    code = fields[store.CODE].casefold()
    if sum(str(p["fields"].get(store.CODE)).casefold() == code for p in catalogue) != 1:
        return None
    prices = {}
    revised = {(m.chat, m.reply_to) for m in messages if m.reply_to and m.author in authors}
    for msg in messages:
        if msg.project and msg.project != row["id"]:
            continue
        if msg.author not in authors or (authors[msg.author] and authors[msg.author] not in (fields.get(store.SELLER) or [])):
            continue
        parts = split_declaration(msg.text)
        if not parts or not _matches(parts[0], row, catalogue, bool(msg.project)):
            if (parts or _REVISION.search(msg.text)) and (_refers(msg.text, row) or msg.project):
                return None
            continue
        if (msg.chat, msg.message) in revised:
            return None
        price = parse_total(msg.text)
        if price is None:
            return None
        prices[price] = msg
    if len(prices) != 1:
        return None
    (amount, currency), message = next(iter(prices.items()))
    return amount, currency, message
