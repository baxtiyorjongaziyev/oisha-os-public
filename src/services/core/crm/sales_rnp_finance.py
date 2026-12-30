"""Read complete service-fee receipts and update only existing seller result rows."""
from __future__ import annotations

import asyncio
import math
import os
import re
from datetime import datetime
from urllib.parse import quote

import httpx

from ..airtable_config import airtable_records_page, airtable_request_headers
from .seller_panel import BASE_ID, SELLERS, TX_TABLE, T_INCOME_UZS, T_SELLER
from .stage_sla import SELLER_NAMES, SELLER_TOPICS
from src.private_identity import real_text

FIN_TX_TABLE = TX_TABLE
FIN_TURI = "fld7NPdhFXdh32iNY"
FIN_MONTH = "fld5rWSui6sprxSq6"
FIN_NET = T_INCOME_UZS
FIN_SELLER = T_SELLER
# Existing owner-panel consumers keep the original primary links.
FIN_SELLER_SLUG = {
    "recDbMupPcviBctAd": real_text("sigmona"),
    "recndwD6R8Wk3CNtY": real_text("omeganzerin"),
    "rec8fmSHRpZi5Rx9N": real_text("tetamura"),
}
_RECEIPT_LINKS = {
    key: (real_text("sigmona") if slug == real_text("sigmon") else slug)
    for slug, seller in SELLERS.items() for key in seller["jamoa"]
}
AIRTABLE_TABLE = os.getenv("RNP_AIRTABLE_TABLE") or "Sotuvchi natijalari"
MAX_PAGES = 100


class ReceiptsUnavailable(RuntimeError):
    """Insufficient evidence for financial calculations or updates."""


def _field_name(value):
    return value.get("name") if isinstance(value, dict) else value


def _seller(links):
    if not isinstance(links, list):
        raise ReceiptsUnavailable
    owners = set()
    for link in links:
        key = link.get("id") if isinstance(link, dict) else link
        if not isinstance(key, str) or not key:
            raise ReceiptsUnavailable
        owners.add(_RECEIPT_LINKS.get(key))
    if len(owners) > 1:
        raise ReceiptsUnavailable
    return next(iter(owners), None)


def _whole_uzs(amount):
    """Whole soʻm. Currency conversion leaves tiyin; drop them so a bonus is never overstated."""
    if type(amount) not in (int, float) or not 0 <= amount < 2**53 or not math.isfinite(amount):
        raise ReceiptsUnavailable
    return int(amount)


class SellerReceipts(dict):
    other_links = 0


def fin_revenue_from_records(records, month):
    """Aggregate only positive or explicitly zero net income for one linked seller."""
    totals = SellerReceipts.fromkeys(SELLER_TOPICS, 0)
    seen = set()
    linked = 0
    for rec in records:
        key, fields = rec.get("id"), rec.get("fields")
        if not isinstance(key, str) or not key or key in seen or not isinstance(fields, dict):
            raise ReceiptsUnavailable
        seen.add(key)
        kind = _field_name(fields.get(FIN_TURI))
        if not isinstance(kind, str) or not kind.strip():
            raise ReceiptsUnavailable
        if kind != "Kirim":
            continue
        period = fields.get(FIN_MONTH)
        if not isinstance(period, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
            raise ReceiptsUnavailable
        if period != month:
            continue
        links = fields.get(FIN_SELLER, [])
        slug = _seller(links)
        if slug is not None:
            totals[slug] += _whole_uzs(fields.get(FIN_NET))
            linked += 1
        elif not links and _whole_uzs(fields.get(FIN_NET)) > 0:
            raise ReceiptsUnavailable
        elif links:
            totals.other_links += 1
    if not seen or not linked:
        raise ReceiptsUnavailable
    return totals


def _url(table):
    from src import config

    if config.AIRTABLE_BASE_ID != BASE_ID:
        raise ReceiptsUnavailable
    return f"https://api.airtable.com/v0/{BASE_ID}/{quote(table, safe='')}"


async def _pages(client, url, fields, *, by_id=False):
    params = [("pageSize", "100"), *(("fields[]", field) for field in fields)]
    if by_id:
        params.append(("returnFieldsByFieldId", "true"))
    rows, seen = [], set()
    offset = None
    for _ in range(MAX_PAGES):
        response = await client.get(url, params=params + ([("offset", offset)] if offset else []))
        batch, offset = airtable_records_page(response, resource="RNP")
        rows.extend(batch)
        if offset is None:
            return rows
        if not batch or offset in seen:
            raise ReceiptsUnavailable
        seen.add(offset)
        await asyncio.sleep(0.25)
    raise ReceiptsUnavailable


async def fetch_fin_revenue(now):
    # A posting can be assigned to a different reporting month than its transaction date.
    async with httpx.AsyncClient(headers=airtable_request_headers(), timeout=30) as client:
        records = await _pages(client, _url(FIN_TX_TABLE), (FIN_TURI, FIN_MONTH, FIN_NET, FIN_SELLER), by_id=True)
    return fin_revenue_from_records(records, now.strftime("%Y-%m"))


def airtable_records(stats, now):
    result = []
    for slug, name in SELLER_NAMES.items():
        row = stats[slug]
        if row.get("source") != "airtable" or row["bonus"] is None:
            raise ReceiptsUnavailable
        revenue = _whole_uzs(row["revenue"])
        nxt = row["next"] or (None, None, None)
        result.append({"fields": {
            "Kalit": slug, "Sotuvchi": name, "Oy": now.strftime("%Y-%m"),
            "Reja": row["plan"], "Fakt tushum": revenue, "Sotuv soni": row["won"],
            "Bajarilish": row["pct"] / 100 if row["pct"] is not None else None,
            "Rejadan qoldi": row["left"], "Oy oxiri prognoz": row["forecast"],
            "Hozirgi bonus": row["bonus"], "Keyingi pogona": nxt[0],
            "Yana sotish kerak": nxt[1], "Keyingi pogonada bonus": nxt[2],
            "Narxsiz sotuvlar": row["zero_price"], "Yangilandi": now.isoformat(timespec="seconds"),
        }})
    return result


def _existing(records):
    index = {}
    for record in records:
        key = record["fields"].get("Kalit")
        if key not in SELLER_NAMES:
            continue
        rid = record.get("id")
        if key in index or not isinstance(rid, str) or not rid or rid in index.values():
            raise ReceiptsUnavailable
        index[key] = rid
    if index.keys() != SELLER_NAMES.keys():
        raise ReceiptsUnavailable
    return index


def _readback_matches(expected, stored):
    for key, value in expected.items():
        actual = stored.get(key)
        if key == "Yangilandi":
            if not isinstance(actual, str):
                return False
            if datetime.fromisoformat(actual.replace("Z", "+00:00")) != datetime.fromisoformat(value):
                return False
        elif type(value) in (float, int):
            if type(actual) not in (float, int) or not math.isclose(actual, value, rel_tol=0, abs_tol=1e-8):
                return False
        elif value != actual:
            return False
    return True


async def sync_airtable(stats, now):
    """Update rolling rows in place, preserving manually assigned interface access."""
    if any(stats[slug]["plan"] is None or stats[slug]["bonus"] is None for slug in SELLER_NAMES):
        return False
    updates = airtable_records(stats, now)
    url = _url(AIRTABLE_TABLE)
    async with httpx.AsyncClient(headers=airtable_request_headers(), timeout=30) as client:
        before = _existing(await _pages(client, url, ("Kalit",)))
        for row in updates:
            row["id"] = before[row["fields"]["Kalit"]]
        response = await client.patch(url, json={"records": updates, "typecast": True})
        saved, tail = airtable_records_page(response, resource="RNP result")
        if tail or len(saved) != len(updates) or _existing(saved) != before:
            return False
        fields = tuple(updates[0]["fields"])
        after = await _pages(client, url, fields)
        if _existing(after) != before:
            return False
        actual = {item["id"]: item["fields"] for item in after}
        return all(_readback_matches(row["fields"], actual[row["id"]]) for row in updates)
