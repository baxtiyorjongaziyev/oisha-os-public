"""Resolve approved income from Telegram or ask the designated finance officer."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
from datetime import datetime, timedelta
from time import time
from typing import Any

import httpx

from src.schedulers.moliya.helpers import select_name
from src.services.core.airtable_config import airtable_request_headers
from src.services.core.crm.team_roster import get_active_staff
from src.services.core.finance import income_source, project_creation_store
from src.services.core.finance import payment_record as pr
from src.services.core.finance import project_match as pm
from src.services.core.finance.project_intake import Draft
from src.settings import settings
from src.time_utils import is_quiet_hours

logger = logging.getLogger(__name__)
CODE = "fld0Z8aLz3XsDiRee"
_FIELDS = ("Turi", "Tranzaksiya", "Izoh", "Summa", "Valyuta", "Sana", "Hisob", "Kategoriya", "Sotuvchi", "Holat")
_LOCK = asyncio.Lock()
_last_scan: datetime | None = None
_NEW = "Yangi | loyiha nomi | xizmat turi | sotuvchi"


def destination() -> tuple[int, int]:
    group = int(getattr(settings, "HISOBCHI_FINANCE_GROUP_ID", None) or 0)
    officers = {int(p.tg_user_id) for p in get_active_staff(roles=["finance"])
                if p.active and p.role == "finance" and p.tg_user_id}
    configured = os.getenv("MOLIYACHI_TELEGRAM_ID", "").strip()
    if configured and configured != "0":
        officer = int(configured) if configured.isdecimal() else 0
        return group, officer if officer in officers else 0
    return group, next(iter(officers)) if len(officers) == 1 else 0


def _valid_id(value: str) -> bool:
    return bool(re.fullmatch(r"rec[A-Za-z0-9]{14}", value or ""))


def _signature(row: dict) -> str:
    data = [row["id"], *(row["fields"].get(k) for k in _FIELDS)]
    for key in ("AI belgisi", "Bizniki emas (boj / reklama)"):
        if row["fields"].get(key):
            data.append((key, row["fields"][key]))
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _unlinked(row: dict) -> bool:
    f = row.get("fields") or {}
    return bool(_valid_id(row.get("id")) and select_name(f.get("Turi")) == "Kirim"
                and not f.get("Loyiha") and select_name(f.get("Holat")) != "Bekor qilingan")


async def open_incomes(now: datetime) -> list[dict]:
    # Include recent delayed closeouts and newly created back-dated receipts.
    start = (now.date() - timedelta(days=3)).isoformat()
    formula = ("AND({Turi}='Kirim',NOT({Loyiha}),"
               f"OR({{Sana}}>=DATETIME_PARSE('{start}'),CREATED_TIME()>=DATETIME_PARSE('{start}')))")
    # Holat is optional. Projecting it explicitly breaks bases without that column.
    return await pr._airtable_list(pr.TX_TABLE, [("filterByFormula", formula)], by_name=True)


async def projects() -> list[dict]:
    return await pr._airtable_list(pr.PROJ_TABLE, [("fields[]", pm.NAME), ("fields[]", CODE)])


def _url(record_id: str) -> str:
    if not _valid_id(record_id):
        raise ValueError("Invalid transaction")
    return f"https://api.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{pr.TX_TABLE}/{record_id}"


async def read_income(record_id: str) -> dict:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(_url(record_id), headers=airtable_request_headers())
        response.raise_for_status()
        return response.json()


async def link_only(record_id: str, project_id: str) -> None:
    if not _valid_id(project_id):
        raise ValueError("Invalid project")
    async with httpx.AsyncClient(timeout=15) as client:
        result = await client.patch(_url(record_id), headers=airtable_request_headers(),
                                    json={"fields": {pr.TX_PROJECT: [project_id]}})
        result.raise_for_status()


def _reference(signature: str, officer: int) -> str:
    return hashlib.sha256(f"{signature}:{officer}".encode()).hexdigest()[:16]


def _question(row: dict, officer: int) -> str:
    fields = row["fields"]
    title = html.escape(str(fields.get("Tranzaksiya") or "Kirim")[:140])
    date = html.escape(str(fields.get("Sana") or "sana nomaʼlum"))
    amount = html.escape(str(fields.get("Summa", "?")))
    currency = html.escape(select_name(fields.get("Valyuta")) or "?")
    url = f"https://airtable.com/{settings.AIRTABLE_BASE_ID}/{pr.TX_TABLE}/{row['id']}"
    return (f'<a href="tg://user?id={officer}">Moliyachi</a>, bu kirim qaysi loyihaga tegishli?\n'
            f'<a href="{url}">{title}</a> · {date} · <b>{amount} {currency}</b>\n'
            "Chekni tekshirib, shu xabarga javoban loyiha kodini (PRJ-…) yoki toʻliq nomini yozing.\n"
            f"Yangi boʻlsa, shu tartibda yozing\n<code>{_NEW}</code>\n"
            "Loyihani oʻzim ochib, kirimni bogʻlayman. "
            f"Kirimni qayta kiritmang.\n#Kirim_{_reference(_signature(row), officer)}")


async def send_question(group: int, text: str) -> int:
    from aiogram import Bot
    from aiogram.types import ForceReply, LinkPreviewOptions

    token = settings.BOT_TOKEN
    async with Bot(token=token.get_secret_value() if hasattr(token, "get_secret_value") else token) as bot:
        sent = await bot.send_message(
            chat_id=group, message_thread_id=int(getattr(settings, "HISOBCHI_KIRIM_TOPIC_ID", None) or 2),
            text=text, parse_mode="HTML", reply_markup=ForceReply(selective=True),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    return sent.message_id


def _reply_key(chat: int, reference: str) -> str:
    return f"income_project_reply:{chat}:{reference}"


async def _ask(db: Any, row: dict, group: int, officer: int) -> None:
    from aiogram.exceptions import TelegramNetworkError

    from src.services.core.finance.airtable_gap_filler import DigestItem, alert_key

    signature = _signature(row)
    # Persist the reference before claiming delivery. A database outage after sending
    # must not orphan an already delivered question or require a duplicate send.
    key = _reply_key(group, _reference(signature, officer))
    if (await db.get_state(f"{key}:retry") or 0) > time():
        return
    state = {"id": row["id"], "signature": signature, "officer": officer}
    if await db.get_state(key) != state:
        await db.set_state(key, state)
        if await db.get_state(key) != state:
            raise RuntimeError("Missing income clarification state")
    job = f"income_project:{group}:{officer}:{row['id']}:{signature}"
    if not await db.claim_job_run(job, "once"):
        return
    try:
        prompt = await send_question(group, _question(row, officer))
    except Exception as exc:
        try:
            if isinstance(exc, (TelegramNetworkError, TimeoutError)):
                # Delivery is uncertain. Keep the existing reference valid and delay retries.
                await db.set_state(f"{key}:retry", time() + 3600)
        finally:
            await db.release_job_run(job, "once")
        raise
    logger.info("[INCOME-PROJECT] clarification sent, message=%s", prompt)
    # The finance officer already got a direct prompt. Suppress only this gap in the general digest.
    await db.claim_job_run(alert_key(DigestItem(row["id"], "", "", "Loyiha", "gap")), "once")


def _same_open(row: dict, state: dict) -> bool:
    return _unlinked(row) and row["id"] == state["id"] and _signature(row) == state["signature"]


async def _process(db: Any, row: dict, group: int, officer: int, quiet: bool) -> None:
    signature = _signature(row)
    key = _reply_key(group, _reference(signature, officer))
    draft = await income_source.approved(row, db, group)
    if draft:
        state = {"id": row["id"], "signature": signature}
        closed, _ = await _apply(draft, state, db)
        if closed:
            if await db.get_state(key):
                await db.set_state(key, None)
            return
        if not _same_open(await read_income(row["id"]), state):
            return
    if not quiet:
        await _ask(db, row, group, officer)


async def scan(now: datetime, db: Any) -> None:
    group, officer = await asyncio.to_thread(destination)
    if group >= 0 or officer <= 0:
        logger.warning("[INCOME-PROJECT] missing finance destination")
        return
    rows = [row for row in await open_incomes(now) if _unlinked(row)]
    quiet = is_quiet_hours(now)
    logger.info("[INCOME-PROJECT] open=%d quiet=%s", len(rows), quiet)
    for row in rows:
        try:
            async with _LOCK:
                await _process(db, row, group, officer, quiet)
        except Exception as exc:  # noqa: BLE001 - isolate one ledger row from the rest
            logger.warning("[INCOME-PROJECT] processing failed: %s", type(exc).__name__)


async def tick(now: datetime) -> None:
    from src.db import get_db

    global _last_scan
    if _last_scan and now - _last_scan < timedelta(minutes=10) and is_quiet_hours(now) == is_quiet_hours(_last_scan):
        return
    _last_scan = now
    try:
        await scan(now, get_db())
    except Exception as exc:  # noqa: BLE001 - keep the finance scheduler alive
        logger.warning("[INCOME-PROJECT] scan failed: %s", type(exc).__name__)


async def _pending(message: Any, db: Any) -> tuple[str, dict] | None:
    reply = getattr(message, "reply_to_message", None)
    if not reply or not getattr(message, "text", None) or message.text.startswith("/"):
        return None
    if message.chat.id != getattr(settings, "HISOBCHI_FINANCE_GROUP_ID", None):
        return None
    bot_id = getattr(getattr(message, "bot", None), "id", None)
    if not bot_id or getattr(getattr(reply, "from_user", None), "id", None) != bot_id:
        return None
    ref = re.search(r"\n#Kirim_([a-f0-9]{16})\Z", getattr(reply, "text", None) or "")
    if not ref or getattr(reply, "forward_origin", None):
        return None
    group, officer = await asyncio.to_thread(destination)
    actor = getattr(getattr(message, "from_user", None), "id", None)
    if group >= 0 or officer <= 0 or message.chat.id != group or actor != officer or getattr(message, "forward_origin", None):
        return None
    key = _reply_key(group, ref.group(1))
    state = await db.get_state(key)
    if isinstance(state, dict) and state.get("officer") == officer and _valid_id(state.get("id")):
        return key, state
    return None


async def is_answer(message: Any, db: Any) -> bool:
    return await _pending(message, db) is not None


def _answer_name(text: str) -> str:
    return " ".join(text.replace("–", "-").replace("—", "-").casefold().split())


def _selection(text: str, rows: list[dict]) -> dict | None:
    value = _answer_name(text)
    field = CODE if re.fullmatch(r"PRJ-\d+", value, re.IGNORECASE) else pm.NAME
    matches = [row for row in rows if _valid_id(row.get("id")) and
               _answer_name(str(row["fields"].get(field) or "")) == value]
    return matches[0] if value and len(matches) == 1 else None


_STALE = "Kirim oʻzgargan yoki bogʻlangan. Airtable’dagi joriy holatini tekshiring."
_UNCLEAR = "Bogʻlanish tasdiqlanmadi. Airtable’ni tekshirib, dastlabki savolga javob bering."


async def _link(project: dict, state: dict) -> tuple[bool, str]:
    tx, pid = state["id"], project["id"]
    row = await read_income(tx)
    if _same_open(row, state):
        await link_only(tx, pid)
        row = await read_income(tx)
    if row.get("id") != tx or _signature(row) != state["signature"]:
        return True, _STALE
    if row["fields"].get("Loyiha") != [pid]:
        return False, _UNCLEAR
    name = project["fields"].get(pm.NAME) or project["fields"].get(CODE)
    logger.info("[INCOME-PROJECT] link verified")
    return True, f"✅ Kirim «{name}» loyihasiga bogʻlandi."


async def _apply(draft: Draft, state: dict, db: Any) -> tuple[bool, str]:
    async def still_open() -> bool:
        return _same_open(await read_income(state["id"]), state)

    project = await project_creation_store.ensure_project(draft, state["id"], db, still_open)
    if project is None:
        if not await still_open():
            return True, _STALE
        return False, ("Loyihani aniq ajrata olmadim. Mavjud boʻlsa, dastlabki savolga PRJ kodini "
                       "yuboring. Yangi boʻlsa, nomi, xizmati va sotuvchisini tekshirib yozing.")
    return await _link(project, state)


async def _resolve(text: str, state: dict, db: Any) -> tuple[bool, str]:
    row = await read_income(state["id"])
    if not _same_open(row, state):
        return True, _STALE
    if text.partition("|")[0].strip().casefold() == "yangi":
        draft = await income_source.clarification(text, row["fields"])
        if not draft:
            return False, ("Nom, xizmat yoki sotuvchi noaniq. Chek bilan solishtirib, dastlabki savolga "
                           f"shu tartibda javob bering\n{_NEW}")
        return await _apply(draft, state, db)
    project = _selection(text, await projects())
    if not project:
        return False, f"Bitta aniq loyiha topilmadi. PRJ kodini yuboring yoki yangi boʻlsa, yozing\n{_NEW}"
    return await _link(project, state)


async def answer(message: Any, db: Any) -> None:
    async with _LOCK:
        pending = await _pending(message, db)
        if not pending:
            return
        key, state = pending
        try:
            closed, response = await _resolve(message.text, state, db)
            if closed:
                await db.set_state(key, None)
        except Exception as exc:  # noqa: BLE001 - keep the original reference open on failure
            logger.warning("[INCOME-PROJECT] reply failed: %s", type(exc).__name__)
            response = "Natijani tekshira olmadim. Dastlabki savolga qayta javob bering."
    await message.reply(response, parse_mode=None)
