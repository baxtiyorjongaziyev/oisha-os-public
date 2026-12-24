"""Moliyachi tasdiqlagan toʻlovni Airtable "Tranzaksiyalar" jadvaliga kirim qilib yozadi."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.services.core.airtable_config import airtable_request_headers
from src.services.core.crm.airtable_payment_sync import (
    PROJ_TABLE,
    TX_DATE,
    TX_NAME,
    TX_NOTE,
    TX_PROJECT,
    _airtable_list,
)
from src.services.core.finance import cbu_exchange_rate, team_directory
from src.services.core.finance.payment_card import ACCOUNTS
from src.settings import settings

logger = logging.getLogger("PaymentRecord")

TX_TABLE = "tblrqxqIzyrvg7XpQ"
TX_TYPE = "fld7NPdhFXdh32iNY"
TX_AMOUNT = "fldgNpJe3vhgyOWMX"
TX_CURRENCY = "fldwRhZCuHJa3XAGr"
TX_RATE = "fld46pSSyluCT0xpx"
TX_CATEGORY = "fld4x83bHx9E2j5Ys"
TX_ACCOUNT = "fldBWjJj0yOtFNk5K"
TX_SELLER = "fldUx6X8PONUivwDI"
TX_DUTY = "fld7MTsfbukSvzpUn"
TX_AI_MARK = "fldlprvYb8QaOFpZW"
AI_ADDED = "🤖 AI agent qoʻshdi"
PROJ_NAME = "fldF6FAkD12yb4jOr"


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", (text or "").lower()).split())


def match_project(client: str, projects: List[Dict[str, Any]]) -> Optional[str]:
    """Nomi mijoz nomi bilan boshlanadigan yagona loyiha; bir nechta boʻlsa None."""
    wanted = _norm(client)
    if len(wanted) < 3:
        return None
    hits = [r["id"] for r in projects
            if (_norm((r.get("fields") or {}).get(PROJ_NAME, "")) + " ").startswith(wanted + " ")]
    return hits[0] if len(hits) == 1 else None


def find_existing(request: Dict[str, Any], link: str, rows: List[Dict[str, Any]]) -> Optional[str]:
    """Shu kartadan yoki moliyachi qoʻlda kiritgan ayni kirim (sana + summa + mijoz)."""
    client = _norm(request["client"])
    for row in rows:
        fields = row.get("fields") or {}
        note = str(fields.get(TX_NOTE) or "")
        if any(line.strip().endswith(link) for line in note.splitlines()):
            return str(row["id"])
        same_client = f" {client} " in f" {_norm(str(fields.get(TX_NAME) or '') + ' ' + note)} "
        if client and same_client and int(fields.get(TX_AMOUNT) or 0) == request["amount"]:
            return str(row["id"])
    return None


async def _day_income(paid_on: str) -> List[Dict[str, Any]]:
    formula = f"AND({{Turi}}='Kirim', IS_SAME({{Sana}}, '{paid_on}', 'day'))"
    return await _airtable_list(TX_TABLE, [
        ("filterByFormula", formula), *[("fields[]", f) for f in (TX_NAME, TX_NOTE, TX_AMOUNT)],
    ])


async def _links(request: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Loyiha va sotuvchi yozuvlari. Topilmasa kirim baribir yoziladi, bogʻlanish boʻsh qoladi."""
    project = seller = None
    try:
        project = match_project(
            request["client"], await _airtable_list(PROJ_TABLE, [("fields[]", PROJ_NAME)]))
    except Exception:
        logger.warning("[PAYMENT] project lookup failed", exc_info=True)
    try:
        seller = team_directory.find_seller(await team_directory.load_team(), request.get("seller") or "")
    except Exception:
        logger.warning("[PAYMENT] seller lookup failed", exc_info=True)
    return project, seller


async def build_fields(request: Dict[str, Any], account: str, approver: str, link: str,
                       stamp: str) -> Dict[str, Any]:
    project, seller = await _links(request)
    title = " ".join(f"{request['client']} {request['service']}".split())
    fields: Dict[str, Any] = {
        TX_NAME: f"🤖 Kirim - {title}",
        TX_DATE: request["date"],
        TX_TYPE: "Kirim",
        TX_AMOUNT: request["amount"],
        TX_CURRENCY: request["currency"],
        TX_CATEGORY: [request["category"][1]],
        TX_ACCOUNT: [ACCOUNTS[account][1]],
        TX_AI_MARK: AI_ADDED,
        TX_NOTE: (f"{request['text'].strip()}\n\n🤖 AI agent (Oisha) qoʻshdi, {stamp}. "
                  f"Tasdiqladi: {approver}.\nManba: {link}"),
    }
    if request.get("duty"):
        fields[TX_DUTY] = request["duty"]
    if request["currency"] == "USD":
        rate = await asyncio.to_thread(cbu_exchange_rate.get_live_usd_rate)
        if cbu_exchange_rate._cached_rate is None:  # zaxira konstanta bilan pul yozilmaydi
            raise RuntimeError("CBU kursi olinmadi")
        fields[TX_RATE] = rate
    else:  # moliyachi soʻmdagi qatorga ham toʻlov kunining kursini yozadi
        rate = await asyncio.to_thread(cbu_exchange_rate.usd_rate_on, request["date"])
        if rate:
            fields[TX_RATE] = rate
    if project:
        fields[TX_PROJECT] = [project]
    if seller:
        fields[TX_SELLER] = [seller]
    return fields


async def record_payment(request: Dict[str, Any], account: str, approver: str, link: str,
                         stamp: str) -> Dict[str, Any]:
    """Kirimni bir marta yozadi. Xatoda istisno koʻtaradi: chaqiruvchi "yozildi" demaydi."""
    existing = find_existing(request, link, await _day_income(request["date"]))
    if existing:
        return {"id": existing, "created": False}
    fields = await build_fields(request, account, approver, link, stamp)
    url = f"https://api.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{TX_TABLE}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, headers=airtable_request_headers(), json={"fields": fields})
    if resp.status_code != 200:
        raise RuntimeError(f"Airtable {resp.status_code}: {resp.text[:200]}")
    return {"id": resp.json()["id"], "created": True,
            "project": bool(fields.get(TX_PROJECT)), "seller": bool(fields.get(TX_SELLER))}
