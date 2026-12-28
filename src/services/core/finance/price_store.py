"""Read the project catalogue and fill a verified, still-blank contract price."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import date, datetime

import httpx

from src.services.core.airtable_config import airtable_request_headers
from src.services.core.finance import cbu_exchange_rate, project_match
from src.services.core.finance import payment_record as pr
from src.settings import settings
from src.time_utils import get_local_timezone

logger = logging.getLogger(__name__)
NAME, SERVICES = project_match.NAME, project_match.SERVICES
CODE = "fld0Z8aLz3XsDiRee"
PRICE = "fldGoqi1Loa0GH6gE"
CURRENCY = "fldkWGb2418YYmJkq"
RATE = "fldofkfRLIvWBWHvt"
STAGE = "fldfyUjRLfqiRVTCN"
START = "fldiT4RhLgJJPqRdW"
SELLER = "fldrUveBL9h6pIyqy"
TXS = "fldOj2UR1K2FCZTMC"
_IDENTITY = (NAME, SERVICES, CODE, SELLER, START, STAGE, PRICE, CURRENCY, RATE)
_CLOSED = ("toxtatil", "bekor", "yakunlangan", "feedbackolindi", "tugatil", "paused", "cancel", "complete")
_WRITE_LOCK = asyncio.Lock()


async def catalogue() -> list[dict]:
    # Include already priced cards so a duplicate title cannot become a unique match.
    return await pr._airtable_list(pr.PROJ_TABLE, [("fields[]", key) for key in (*_IDENTITY, TXS)])


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"rec[A-Za-z0-9]{14}", value))


def eligible(row: dict) -> bool:
    f = row.get("fields") or {}
    stage = project_match.normalize(str(f.get(STAGE) or "")).replace("ö", "o").replace(" ", "")
    return (
        _valid_id(row.get("id"))
        and isinstance(f.get(NAME), str) and bool(f[NAME].strip())
        and bool(re.fullmatch(r"PRJ-[0-9]+", str(f.get(CODE) or "")))
        and f.get(PRICE) is None
        and not any(word in stage for word in _CLOSED)
    )


def snapshot(row: dict) -> str:
    fields = row.get("fields") or {}
    identity = [row["id"], *(fields.get(key) for key in _IDENTITY)]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _positive(value: object) -> bool:
    return type(value) in (float, int) and 0 < value < 2 ** 53


def _select(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    return value.strip() if isinstance(value, str) else ""


def _project_day(row: dict) -> str:
    start = row["fields"].get(START)
    if start:
        return date.fromisoformat(start).isoformat()
    created = datetime.fromisoformat(row["createdTime"])
    if not created.tzinfo:
        raise ValueError("Missing creation timezone")
    return created.astimezone(get_local_timezone()).date().isoformat()


async def _receipt_rate(row: dict) -> float | None:
    ids = [v for v in row["fields"].get(TXS) or [] if _valid_id(v)]
    dated = []
    for i in range(0, len(ids), 40):
        chunk = ids[i:i + 40]
        formula = "OR(" + ",".join(f"RECORD_ID()='{rid}'" for rid in chunk) + ")"
        # Optional status column is absent on some ledgers.
        records = await pr._airtable_list(pr.TX_TABLE, [("filterByFormula", formula)], by_name=True)
        for tx in records:
            f = tx.get("fields") or {}
            if tx.get("id") not in chunk or _select(f.get("Turi")) != "Kirim" or f.get("Loyiha") != [row["id"]]:
                continue
            if "bekor" in _select(f.get("Holat")).casefold() or not _positive(f.get("Kurs")):
                continue
            if f.get("Sana") and _select(f.get("Valyuta")) in ("USD", "UZS"):
                dated.append((date.fromisoformat(f["Sana"]), f["Kurs"]))
    if not dated:
        return await asyncio.to_thread(cbu_exchange_rate.usd_rate_on, _project_day(row))
    first = min(day for day, _ in dated)
    rates = {rate for day, rate in dated if day == first}
    if len(rates) == 1:
        return rates.pop()
    # Conflicting receipt rates can only be resolved using their own effective date.
    return await asyncio.to_thread(cbu_exchange_rate.usd_rate_on, first.isoformat())


async def _read(client: httpx.AsyncClient, url: str) -> dict:
    response = await client.get(url, params={"returnFieldsByFieldId": "true"})
    response.raise_for_status()
    return response.json()


def _unchanged(row: dict, rid: str, expected: str) -> bool:
    return row.get("id") == rid and eligible(row) and snapshot(row) == expected


BeforePatch = Callable[[float], Awaitable[None]]


async def _save(client: httpx.AsyncClient, rid: str, expected: str, amount: int, currency: str,
                before_patch: BeforePatch | None) -> str:
    url = f"https://api.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{pr.PROJ_TABLE}/{rid}"
    row = await _read(client, url)
    if not _unchanged(row, rid, expected):
        return "stale"
    fields = row["fields"]
    patch = {PRICE: amount}
    if fields.get(CURRENCY) is None:
        patch[CURRENCY] = currency
    elif fields[CURRENCY] != currency:
        return "conflict"
    rate = fields.get(RATE)
    if rate is None:
        rate = await _receipt_rate(row)
        if not _positive(rate):
            return "retry"
        patch[RATE] = rate
    elif not _positive(rate):
        return "conflict"
    if before_patch:
        await before_patch(rate)
    if before_patch or RATE in patch:
        # A human may have edited the project during the ledger or CBU requests.
        fresh = await _read(client, url)
        if not _unchanged(fresh, rid, expected):
            return "stale"
        if fresh["fields"].get(TXS) != fields.get(TXS):
            return "retry"
    response = await client.patch(url, json={"fields": patch})
    response.raise_for_status()
    check = await _read(client, url)
    values = check.get("fields") or {}
    if check.get("id") != rid or values.get(PRICE) != amount:
        return "retry"
    if values.get(CURRENCY) != currency or values.get(RATE) != rate:
        return "conflict"
    return "saved"


async def apply_price(record_id: str, expected: str, amount: int, currency: str,
                      *, before_patch: BeforePatch | None = None) -> str:
    """Return saved only after read-back. Subsequent attempts always re-read first."""
    if not _valid_id(record_id) or type(amount) is not int or not 0 < amount < 2 ** 53:
        return "conflict"
    if currency not in ("USD", "UZS"):
        return "conflict"
    try:
        async with _WRITE_LOCK, httpx.AsyncClient(timeout=15, headers=airtable_request_headers()) as client:
            return await _save(client, record_id, expected, amount, currency, before_patch)
    except (httpx.HTTPError, OSError, RuntimeError, KeyError, ValueError, TypeError) as exc:
        logger.warning("[PROJECT-PRICE] store failed: %s", type(exc).__name__)
        return "retry"
