"""Chek qoralamasini Airtable "Tranzaksiyalar" bilan solishtiradi va tasdiqdan keyin yozadi."""
from __future__ import annotations

import base64
import logging
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.services.core.airtable_config import airtable_request_headers
from src.services.core.crm.airtable_payment_sync import TX_DATE, TX_NAME, TX_NOTE, TX_PROJECT, _airtable_list
from src.services.core.finance import payment_record as pr
from src.services.core.finance.payment_card import ACCOUNTS
from src.services.core.finance.receipts.draft import IN, MOVE, OUT, USD, UZS, currency_of, money
from src.settings import settings

logger = logging.getLogger("ReceiptLedger")

TX_FILE = "fldaD2ScyJd6Bet8N"
TX_TO = "fldxvILuE9LtyC642"  # Transfer: qabul qiluvchi hisob
TX_NATURE = "fld7EKURijeY3rrAV"  # Moliyaviy mohiyat
NEAR_DAYS = 1  # moliyachi chekni ertasi kuni kiritsa, sana bir kunga farq qilishi mumkin
MAX_ATTACHMENT = 5 * 1024 * 1024  # Airtable uploadAttachment chegarasi
NUMBER_LABEL = "Chek raqami:"
_NUMBER_RE = re.compile(rf"{NUMBER_LABEL}\s*(\S+)")


def record_url(record_id: str) -> str:
    return f"https://airtable.com/{settings.AIRTABLE_BASE_ID}/{pr.TX_TABLE}/{record_id}"


def _number_of(draft: Dict[str, Any]) -> str:
    number = str(draft.get("receipt_no") or "")
    return number if len(number) >= 6 else ""  # qisqa raqam boshqa chekda ham uchrashi mumkin


def match(draft: Dict[str, Any], link: str, rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """`exact`: aynan shu chek. `similar`: turi, summasi va sanasi yoki faqat raqami bir xil, odam hal qiladi."""
    number, similar, numbered = _number_of(draft), None, None
    paid_on = date.fromisoformat(draft["date"])
    amounts = {draft["amount"], round(draft["amount"] - (draft.get("commission") or 0.0), 2),
               round(draft["amount"] + (draft.get("fee") or 0.0), 2)}
    kinds = (MOVE, OUT) if draft["kind"] == MOVE else (draft["kind"],)  # oʻtkazma avval xarajat deb yozilgan boʻlishi mumkin
    for row in rows:
        fields = row.get("fields") or {}
        note = str(fields.get(TX_NOTE) or "")
        known = _NUMBER_RE.search(note)
        found = {"id": str(row["id"]), "name": str(fields.get(TX_NAME) or ""),
                 "date": str(fields.get(TX_DATE) or ""), "amount": float(fields.get(pr.TX_AMOUNT) or 0),
                 "currency": str(fields.get(pr.TX_CURRENCY) or UZS)}
        same_amount = any(abs(found["amount"] - amount) < 1 for amount in amounts)
        same_number = bool(number and re.search(rf"(?<![A-Za-z0-9]){re.escape(number)}(?![A-Za-z0-9])", note))
        if any(line.strip().endswith(link) for line in note.splitlines()) or (same_number and same_amount):
            return {**found, "kind": "exact"}
        if same_number:  # bank toʻlov va uning komissiyasiga bitta raqam beradi
            numbered = numbered or {**found, "kind": "similar"}
            continue
        if similar or (number and known and known.group(1) != number):
            continue  # ikkala chekning raqami bor va har xil: bu boshqa toʻlov
        if fields.get(pr.TX_TYPE) not in kinds or not found["date"] or found["currency"] != currency_of(draft):
            continue
        near = abs((date.fromisoformat(found["date"][:10]) - paid_on).days) <= NEAR_DAYS
        if near and same_amount:
            similar = {**found, "kind": "similar"}
    if similar and numbered:
        similar["also"] = numbered  # odam ikkalasini ham koʻrib hal qiladi
    return similar or numbered


async def find_duplicate(draft: Dict[str, Any], link: str) -> Optional[Dict[str, Any]]:
    paid_on = date.fromisoformat(draft["date"])
    edge = timedelta(days=NEAR_DAYS + 1)
    checks = [f"AND(IS_AFTER({{Sana}}, '{paid_on - edge}'), IS_BEFORE({{Sana}}, '{paid_on + edge}'))",
              f"FIND('{link}', {{Izoh}} & '')"]
    if _number_of(draft):
        checks.append(f"FIND('{_number_of(draft)}', {{Izoh}} & '')")
    rows = await _airtable_list(pr.TX_TABLE, [
        ("filterByFormula", f"OR({', '.join(checks)})"),
        *[("fields[]", f) for f in (TX_NAME, TX_DATE, TX_NOTE, pr.TX_TYPE, pr.TX_AMOUNT, pr.TX_CURRENCY)],
    ])
    return match(draft, link, rows)


async def build_fields(draft: Dict[str, Any], account: str, approver: str, link: str, stamp: str) -> Dict[str, Any]:
    currency = currency_of(draft)
    if ACCOUNTS[account][2] != currency:
        raise ValueError("Hisob valyutasi summaga mos emas")
    moving, to = draft["kind"] == MOVE, draft.get("to")
    if moving and (not to or to == account or ACCOUNTS[to][2] != currency):
        raise ValueError("Oʻtkazmaning qabul qiluvchi hisobi notoʻgʻri")
    if currency == USD and not draft.get("usd_rate"):  # kurssiz dollar hisobotda notoʻgʻri soʻmga aylanadi
        raise RuntimeError("CBU kursi olinmadi")
    note = [draft["caption"].strip(), "",
            f"🤖 AI agent (Oisha) chekdan oʻqib qoʻshdi, {stamp}. Tasdiqladi: {approver}."]
    if draft.get("receipt_no"):
        note.append(f"{NUMBER_LABEL} {draft['receipt_no']}")
    if draft.get("commission"):
        note.append(f"Shundan komissiya: {money(draft['commission'], currency)}")
    if moving and draft.get("fee"):
        note.append(f"Komissiya {money(draft['fee'], currency)} bu summaga kirmagan, alohida chiqim.")
    name = f"{ACCOUNTS[account][0]} → {ACCOUNTS[to][0]} ({draft['purpose']})" if moving else draft["purpose"]
    fields: Dict[str, Any] = {
        TX_NAME: f"🤖 {draft['kind']} - {name}",
        TX_DATE: draft["date"],
        pr.TX_TYPE: draft["kind"],
        pr.TX_AMOUNT: draft["amount"],
        pr.TX_CURRENCY: currency,
        pr.TX_CATEGORY: [draft["category"][1]],
        pr.TX_ACCOUNT: [ACCOUNTS[account][1]],
        pr.TX_AI_MARK: pr.AI_ADDED,
        TX_NOTE: "\n".join([*note, f"Manba: {link}"]).strip(),
    }
    if draft.get("usd_rate"):
        fields[pr.TX_RATE] = draft["usd_rate"]
    if moving:
        fields.update({TX_TO: [ACCOUNTS[to][1]], TX_NATURE: "Ichki transfer"})
    if draft["kind"] == IN:
        if draft.get("duty"):
            fields[pr.TX_DUTY] = draft["duty"]
        project, seller = await pr._links(draft)
        if project:
            fields[TX_PROJECT] = [project]
        if seller:
            fields[pr.TX_SELLER] = [seller]
    return fields


async def write(draft: Dict[str, Any], account: str, approver: str, link: str, stamp: str) -> Tuple[str, float]:
    """Yozuv ID va Airtable saqlagan summa. Xatoda istisno: chaqiruvchi "yozildi" demaydi."""
    fields = await build_fields(draft, account, approver, link, stamp)
    url = f"https://api.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{pr.TX_TABLE}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, headers=airtable_request_headers(),
                                 json={"fields": fields, "returnFieldsByFieldId": True})
    if resp.status_code != 200:
        raise RuntimeError(f"Airtable {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    return str(data["id"]), float((data.get("fields") or {}).get(pr.TX_AMOUNT) or 0)


async def attach(record_id: str, data: bytes, mime: str, filename: str) -> bool:
    """Chek faylini "Hujjat" ustuniga qoʻshadi. Ulanmasa yozuv qoladi, xabarda aytiladi."""
    if len(data) > MAX_ATTACHMENT:
        return False
    url = f"https://content.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{record_id}/{TX_FILE}/uploadAttachment"
    payload = {"contentType": mime, "filename": filename, "file": base64.b64encode(data).decode("ascii")}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, headers=airtable_request_headers(), json=payload)
    except httpx.HTTPError as exc:
        logger.warning("[RECEIPT] attachment failed: %s", type(exc).__name__)
        return False
    if resp.status_code != 200:
        logger.warning("[RECEIPT] attachment rejected: %s", resp.status_code)
    return resp.status_code == 200
