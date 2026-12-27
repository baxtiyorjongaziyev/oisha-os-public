"""Ask the designated finance officer about unmatched income, then link only that row."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any

import httpx

from src.services.core.airtable_config import airtable_request_headers
from src.services.core.crm.team_roster import get_active_staff
from src.services.core.finance import payment_record as pr
from src.services.core.finance import project_match as pm
from src.settings import settings
from src.time_utils import is_quiet_hours

logger = logging.getLogger(__name__)
CODE = "fld0Z8aLz3XsDiRee"
_FIELDS = (pr.TX_TYPE, pr.TX_NAME, pr.TX_NOTE, pr.TX_AMOUNT, pr.TX_CURRENCY, pr.TX_DATE,
           pr.TX_ACCOUNT, pr.TX_CATEGORY, pr.TX_SELLER)
_LOCK = asyncio.Lock()
_last_scan: datetime | None = None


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
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _unlinked(row: dict) -> bool:
    f = row.get("fields") or {}
    return bool(_valid_id(row.get("id")) and f.get(pr.TX_TYPE) == "Kirim" and not f.get(pr.TX_PROJECT))


async def open_incomes(now: datetime) -> list[dict]:
    # Include recent delayed closeouts and newly created back-dated receipts.
    start = (now.date() - timedelta(days=3)).isoformat()
    formula = ("AND({Turi}='Kirim',NOT({Loyiha}),"
               f"OR({{Sana}}>=DATETIME_PARSE('{start}'),CREATED_TIME()>=DATETIME_PARSE('{start}')))")
    return await pr._airtable_list(pr.TX_TABLE, [
        ("filterByFormula", formula), *[("fields[]", f) for f in (*_FIELDS, pr.TX_PROJECT)],
    ])


async def projects() -> list[dict]:
    return await pr._airtable_list(pr.PROJ_TABLE, [("fields[]", pm.NAME), ("fields[]", CODE)])


def _url(record_id: str) -> str:
    if not _valid_id(record_id):
        raise ValueError("Invalid transaction")
    return f"https://api.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{pr.TX_TABLE}/{record_id}"


async def read_income(record_id: str) -> dict:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(_url(record_id), headers=airtable_request_headers(),
                                    params={"returnFieldsByFieldId": "true"})
        response.raise_for_status()
        return response.json()


async def link_only(record_id: str, project_id: str) -> None:
    if not _valid_id(project_id):
        raise ValueError("Invalid project")
    async with httpx.AsyncClient(timeout=15) as client:
        result = await client.patch(_url(record_id), headers=airtable_request_headers(),
                                    json={"fields": {pr.TX_PROJECT: [project_id]}})
        result.raise_for_status()


def _question(row: dict, officer: int) -> str:
    fields = row["fields"]
    title = html.escape(str(fields.get(pr.TX_NAME) or "Kirim")[:140])
    date = html.escape(str(fields.get(pr.TX_DATE) or "sana nomaʼlum"))
    amount = html.escape(str(fields.get(pr.TX_AMOUNT, "?")))
    currency = html.escape(str(fields.get(pr.TX_CURRENCY) or "?"))
    url = f"https://airtable.com/{settings.AIRTABLE_BASE_ID}/{pr.TX_TABLE}/{row['id']}"
    return (f'<a href="tg://user?id={officer}">Moliyachi</a>, bu kirim qaysi loyihaga tegishli?\n'
            f'<a href="{url}">{title}</a> · {date} · <b>{amount} {currency}</b>\n'
            "Chekni tekshirib, shu xabarga javoban Airtable’dagi loyiha kodini (PRJ-…) "
            "yoki toʻliq nomini yozing. Loyiha hali ochilmagan boʻlsa, ochilgach kodini yuboring. "
            "Kirimni qayta kiritmang.")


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


def _reply_key(chat: int, prompt: int) -> str:
    return f"income_project_reply:{chat}:{prompt}"


async def _ask(db: Any, row: dict, group: int, officer: int) -> None:
    from src.services.core.finance.airtable_gap_filler import DigestItem, alert_key

    signature = _signature(row)
    job = f"income_project:{group}:{officer}:{row['id']}:{signature}"
    if not await db.claim_job_run(job, "once"):
        return
    try:
        prompt = await send_question(group, _question(row, officer))
    except Exception:
        await db.release_job_run(job, "once")
        raise
    key = _reply_key(group, prompt)
    state = {"id": row["id"], "signature": signature, "officer": officer}
    for attempt in range(3):
        try:
            await db.set_state(key, state)
            if await db.get_state(key) == state:
                break
        except Exception as exc:
            logger.warning("[INCOME-PROJECT] state retry: %s", type(exc).__name__)
        await asyncio.sleep(0.2 * (attempt + 1))
    else:
        logger.error("[INCOME-PROJECT] could not persist reply, message=%s", prompt)
        return
    logger.info("[INCOME-PROJECT] clarification sent, message=%s", prompt)
    # The finance officer already got a direct prompt. Suppress only this gap in the general digest.
    await db.claim_job_run(alert_key(DigestItem(row["id"], "", "", "Loyiha", "gap")), "once")


async def scan(now: datetime, db: Any) -> None:
    group, officer = await asyncio.to_thread(destination)
    if group >= 0 or officer <= 0:
        logger.warning("[INCOME-PROJECT] missing finance destination")
        return
    rows = [row for row in await open_incomes(now) if _unlinked(row)]
    quiet = is_quiet_hours(now)
    logger.info("[INCOME-PROJECT] open=%d quiet=%s", len(rows), quiet)
    if quiet:
        return
    for row in rows:
        try:
            await _ask(db, row, group, officer)
        except Exception as exc:
            logger.warning("[INCOME-PROJECT] clarification failed: %s", type(exc).__name__)


async def tick(now: datetime) -> None:
    from src.db import get_db

    global _last_scan
    if _last_scan and now - _last_scan < timedelta(minutes=10) and is_quiet_hours(now) == is_quiet_hours(_last_scan):
        return
    _last_scan = now
    try:
        await scan(now, get_db())
    except Exception as exc:
        logger.warning("[INCOME-PROJECT] scan failed: %s", type(exc).__name__)


async def _pending(message: Any, db: Any) -> tuple[str, dict] | None:
    reply = getattr(message, "reply_to_message", None)
    if not reply or not getattr(message, "text", None) or message.text.startswith("/"):
        return None
    if message.chat.id != getattr(settings, "HISOBCHI_FINANCE_GROUP_ID", None):
        return None
    group, officer = await asyncio.to_thread(destination)
    actor = getattr(getattr(message, "from_user", None), "id", None)
    if group >= 0 or officer <= 0 or message.chat.id != group or actor != officer or getattr(message, "forward_origin", None):
        return None
    key = _reply_key(group, reply.message_id)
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


async def _resolve(text: str, state: dict) -> tuple[bool, str]:
    project = _selection(text, await projects())
    if not project:
        return False, "Bitta aniq loyiha topilmadi. Dastlabki savolga loyiha kodi bilan javob bering."
    tx, pid = state["id"], project["id"]
    row = await read_income(tx)
    if not _unlinked(row) or _signature(row) != state["signature"]:
        return True, "Kirim oʻzgargan yoki bogʻlangan. Hech narsa oʻzgartirmadim."
    await link_only(tx, pid)
    check = await read_income(tx)
    if _signature(check) != state["signature"] or check["fields"].get(pr.TX_PROJECT) != [pid]:
        return False, "Bogʻlanish tasdiqlanmadi. Airtable’ni tekshirib, dastlabki savolga javob bering."
    name = project["fields"].get(pm.NAME) or project["fields"].get(CODE)
    return True, f"✅ Kirim «{name}» loyihasiga bogʻlandi."


async def answer(message: Any, db: Any) -> None:
    async with _LOCK:
        pending = await _pending(message, db)
        if not pending:
            return
        key, state = pending
        try:
            closed, response = await _resolve(message.text, state)
            if closed:
                await db.set_state(key, None)
        except Exception as exc:
            logger.warning("[INCOME-PROJECT] reply failed: %s", type(exc).__name__)
            response = "Natijani tekshira olmadim. Dastlabki savolga qayta javob bering."
    await message.reply(response, parse_mode=None)
