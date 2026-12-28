"""Complete blank project prices from trusted declarations or a scoped finance reply."""
from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
from datetime import datetime, timedelta
from time import time
from typing import Any

from src.services.core.finance import income_projects as income
from src.services.core.finance import price_evidence as evidence
from src.services.core.finance import price_store as store
from src.services.core.finance import price_terms
from src.services.core.finance.payment_record import PROJ_TABLE
from src.settings import settings
from src.time_utils import is_quiet_hours

logger = logging.getLogger(__name__)
_LOCK = asyncio.Lock()
_UNVERIFIED = "project_price_unverified"
_last_scan: datetime | None = None
_MARKER = re.compile(r"\n#Narx_([a-f0-9]{20})\Z")


def _key(reference: str) -> str:
    return "project_price:" + reference


def _state(row: dict, group: int, officer: int) -> dict:
    signature = store.snapshot(row)
    ref = hashlib.sha256(f"{signature}:{group}:{officer}".encode()).hexdigest()[:20]
    return {"id": row["id"], "code": row["fields"][store.CODE], "signature": signature,
            "group": group, "officer": officer, "ref": ref}


def _question(row: dict, state: dict) -> str:
    fields = row["fields"]
    title = html.escape(str(fields[store.NAME])[:180])
    services = html.escape(", ".join(fields.get(store.SERVICES) or [])[:160])
    url = f"https://airtable.com/{settings.AIRTABLE_BASE_ID}/{PROJ_TABLE}/{row['id']}"
    label = f"{state['code']} · {title}" + (f" · {services}" if services else "")
    return (f'<a href="tg://user?id={state["officer"]}">Moliyachi</a>, '
            f'<a href="{url}">{label}</a> uchun mijoz bilan jami qancha kelishilgan?\n'
            "Sotuvchi bilan tekshirib, bugun ish yakunigacha shu xabarga javoban toʻliq narxni "
            "valyutasi bilan yozing. Faqat summa va USD yoki UZS yetarli. "
            "Avans yoki qoldiqni yozmang. Aniqlab boʻlmasa, sababini yozing.\n"
            f"#Narx_{state['ref']}")


async def _remember(db: Any, state: dict) -> None:
    key = _key(state["ref"])
    await db.set_state(key, state)
    if await db.get_state(key) != state:
        raise RuntimeError("Project price state not persisted")


async def _ask(db: Any, row: dict, state: dict) -> None:
    # Save a usable reply reference before delivery. A timeout can mean Telegram
    # delivered the message, so let the officer reply even during the retry delay.
    current = await db.get_state(_key(state["ref"])) or {}
    if current.get("status") in ("asked", "saved", "confirmed") or current.get("retry_at", 0) > time():
        return
    if not await db.claim_job_run(_key(state["ref"]), str(int(time()) // 3600)):
        return
    reserved = dict(state, status="sending", retry_at=time() + 3600)
    await _remember(db, reserved)
    message_id = await income.send_question(state["group"], _question(row, state))
    await _remember(db, dict(state, status="asked", prompt=message_id))
    logger.info("[PROJECT-PRICE] asked %s message=%s", state["code"], message_id)


async def _set_attempts(db: Any, attempts: dict) -> None:
    await db.set_state(_UNVERIFIED, attempts)
    if await db.get_state(_UNVERIFIED) != attempts:
        raise RuntimeError("Missing pending project price")


async def _reconciled_catalogue(db: Any) -> list[dict]:
    # A successful PATCH followed by a timeout removes the row from the blank
    # list. Verify the original proof against the full catalogue before filtering.
    async with _LOCK:
        catalogue = await store.catalogue()
        pending = await db.get_state(_UNVERIFIED) or {}
        if not pending:
            return catalogue
        by_id = {row["id"]: row for row in catalogue}
        for rid, proof in pending.items():
            fields = by_id.get(rid, {}).get("fields", {})
            if fields.get(store.PRICE) is None:
                continue  # A still-blank card follows the ordinary rescan/confirmation path.
            matches = (fields.get(store.CODE) == proof["code"] and fields[store.PRICE] == proof["amount"]
                       and fields.get(store.CURRENCY) == proof["currency"] and fields.get(store.RATE) == proof["rate"])
            status = "saved" if matches else "conflict"
            await _remember(db, dict(proof, status=status, verified_at=int(time())))
            logger.info("[PROJECT-PRICE] reconciled %s %s", proof["code"], status)
        await _set_attempts(db, {})
        return catalogue


async def _write(db: Any, state: dict) -> str:
    # Save only the source reference, never raw messages or other clients' data.
    pending = dict(await db.get_state(_UNVERIFIED) or {})

    async def prepare(rate: float) -> None:
        pending[state["id"]] = dict(state, rate=rate)
        await _set_attempts(db, dict(pending))

    result = await store.apply_price(state["id"], state["signature"], state["amount"], state["currency"],
                                     before_patch=prepare)
    if result == "saved":
        await _remember(db, dict(state, status="saved", verified_at=int(time())))
    if result != "retry" and pending.pop(state["id"], None):
        await _set_attempts(db, pending)
    logger.info("[PROJECT-PRICE] %s %s source=%s/%s", state["code"], result,
                state["source_chat"], state["source_message"])
    return result


async def _attempt(db: Any, state: dict, row: dict, match: tuple | None, quiet: bool) -> None:
    async with _LOCK:
        previous = await db.get_state(_key(state["ref"])) or {}
        if previous.get("status") in ("confirmed", "saved", "sending"):
            return
        asked = previous.get("status") == "asked"
        if match:
            amount, currency, source = match
            proof = dict(previous if asked else state, status="asked" if asked else "candidate",
                         amount=amount, currency=currency,
                         source_chat=source.chat, source_message=source.message, source_author=source.author)
            await _remember(db, proof)
            result = await _write(db, proof)
            if result != "conflict":
                return
        if not quiet and not asked:
            await _ask(db, row, state)


async def _resume(db: Any, state: dict, row: dict, quiet: bool) -> bool:
    async with _LOCK:
        previous = await db.get_state(_key(state["ref"])) or {}
        status = previous.get("status")
        if status == "confirmed":
            result = await _write(db, previous)
            if result == "conflict":
                await _remember(db, dict(previous, status="asked"))
            return True
        if status == "sending" and not quiet:
            await _ask(db, row, state)
        # Keep listening for later explicit declarations without repeating a question.
        return status in ("sending", "saved")


async def scan(now: datetime, db: Any) -> None:
    group, officer = await asyncio.to_thread(income.destination)
    if group >= 0 or officer <= 0:
        logger.warning("[PROJECT-PRICE] no verified finance destination")
        return
    catalogue = await _reconciled_catalogue(db)
    quiet = is_quiet_hours(now)
    rows = [r for r in catalogue if store.eligible(r)]
    pending = []
    for row in rows:
        state = _state(row, group, officer)
        try:
            if not await _resume(db, state, row, quiet):
                pending.append((row, state))
        except Exception as exc:  # noqa: BLE001 - isolate individual Telegram delivery failures
            logger.warning("[PROJECT-PRICE] resume failed %s: %s", state["code"], type(exc).__name__)
    logger.info("[PROJECT-PRICE] scanned=%d missing=%d new=%d quiet=%s",
                len(catalogue), len(rows), len(pending), quiet)
    if not pending:
        return
    try:
        authors, messages = await asyncio.wait_for(
            evidence.telegram([r for r, _ in pending], now, group, officer), timeout=50)
    except Exception as exc:  # noqa: BLE001 - ask finance on any incomplete history
        # Never infer a price from partial history.
        logger.warning("[PROJECT-PRICE] history unavailable: %s", type(exc).__name__)
        authors, messages = {}, []
    for row, state in pending:
        try:
            match = evidence.select(row, catalogue, authors, messages)
            await _attempt(db, state, row, match, quiet)
        except Exception as exc:  # noqa: BLE001 - isolate each card
            logger.warning("[PROJECT-PRICE] process failed %s: %s", state["code"], type(exc).__name__)


async def tick(now: datetime) -> None:
    from src.db import get_db

    global _last_scan
    if _last_scan and now - _last_scan < timedelta(minutes=10) and is_quiet_hours(_last_scan) == is_quiet_hours(now):
        return
    _last_scan = now
    try:
        await scan(now, get_db())
    except Exception as exc:  # noqa: BLE001 - do not interrupt other finance jobs
        logger.warning("[PROJECT-PRICE] scan failed: %s", type(exc).__name__)


async def _pending(message: Any, db: Any) -> dict | None:
    reply = getattr(message, "reply_to_message", None)
    if not reply or not getattr(message, "text", None) or message.text.startswith("/") or getattr(message, "forward_origin", None):
        return None
    if message.chat.id != getattr(settings, "HISOBCHI_FINANCE_GROUP_ID", None):
        return None
    marker = _MARKER.search(getattr(reply, "text", None) or "")
    bot = getattr(getattr(message, "bot", None), "id", None)
    if not marker or not bot or getattr(getattr(reply, "from_user", None), "id", None) != bot:
        return None
    if getattr(reply, "forward_origin", None) or getattr(message, "sender_chat", None):
        return None
    group, officer = await asyncio.to_thread(income.destination)
    actor = getattr(getattr(message, "from_user", None), "id", None)
    if group >= 0 or group != message.chat.id or officer <= 0 or actor != officer:
        return None
    state = await db.get_state(_key(marker[1]))
    if not isinstance(state, dict) or state.get("status") not in ("sending", "asked"):
        return None
    if state["group"] != group or state["officer"] != officer or state["ref"] != marker[1]:
        return None
    if state.get("prompt") and state["prompt"] != reply.message_id:
        return None
    return state


async def is_answer(message: Any, db: Any) -> bool:
    return await _pending(message, db) is not None


async def _resolve(message: Any, db: Any, state: dict) -> str:
    price = price_terms.parse_total(message.text, direct=True)
    if not price:
        return "Jami narx aniq emas. Aniqlangach, dastlabki savolga faqat jami summa va valyuta bilan javob bering."
    amount, currency = price
    proof = dict(state, status="confirmed", amount=amount, currency=currency, source_chat=state["group"],
                 source_message=message.message_id, source_author=state["officer"])
    await _remember(db, proof)
    result = await _write(db, proof)
    if result == "saved":
        return f"✅ {state['code']} uchun kelishilgan narx saqlandi. {amount:,} {currency}".replace(",", " ")
    if result == "retry":
        return "Javob saqlandi. Airtable’da natija hali tasdiqlanmadi. Qayta tekshiraman."
    if result == "conflict":
        await _remember(db, state)
        return "Valyuta yoki kursda tafovut bor. Kartani tekshiring va dastlabki savolga qayta javob bering."
    await _remember(db, dict(proof, status="closed"))
    return "Karta oʻzgargan yoki narx allaqachon kiritilgan. Hech narsani almashtirmadim."


async def answer(message: Any, db: Any) -> None:
    async with _LOCK:
        state = await _pending(message, db)
        if not state:
            return
        response = await _resolve(message, db, state)
    await message.reply(response, parse_mode=None)
