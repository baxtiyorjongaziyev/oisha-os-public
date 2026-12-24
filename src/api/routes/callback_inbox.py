"""Website callback handoff UI. No external delivery or deal edits."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.api.routes.callback_comparison import matching_ids, page_stamp
from src.services.core.crm.parallel import runtime
from src.services.core.crm.parallel.duplicates import digits, phone_index
from src.services.core.crm.parallel import phone_guard
from src.services.core.leads import callback_assignments as assignments
from src.services.core.leads import callback_outcomes as outcomes
from src.services.core.leads import callback_receipts, callback_request, callback_roster

_UNAVAILABLE = (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError, LookupError, OverflowError)
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
_TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent.parent / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
)


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=0, le=2**63-2)
    stamp: str = Field(pattern=r"^[a-f0-9]{64}$")
    seller: str | None = Field(pattern=r"^[a-f0-9]{64}$")


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: int = Field(ge=0, le=2**63-2)
    outcome: str = Field(max_length=24)

    @field_validator("outcome")
    @classmethod
    def known_outcome(cls, value):
        if value not in outcomes.LABELS:
            raise ValueError("Invalid outcome")
        return value


def _page(template, *, interactive=False, **values):
    csp = "default-src 'none'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    if interactive:
        csp += "; script-src 'self'; connect-src 'self'"
    page = _TEMPLATES.get_template(template).render(**values)
    return HTMLResponse(page, headers={**HEADERS, "Content-Security-Policy": csp})


async def owner_page(before, related):
    try:
        review = await asyncio.to_thread(callback_receipts.review, before, related=related)
        directory = await asyncio.to_thread(callback_roster.directory) if review and review["items"] else {}
    except _UNAVAILABLE:
        raise HTTPException(503, "Soʻrovlar jurnalini oʻqib boʻlmadi.", headers=HEADERS) from None
    return _page("parallel_callbacks.html", interactive=True, review=review,
                 mode=callback_request.intake_mode(), related=related, before=before, compare_key=page_stamp(review),
                 choices={key: s.name for key, s in directory.items()})


async def seller_page(subject, page):
    try:
        requests = await asyncio.to_thread(assignments.inbox, subject, page)
    except PermissionError:
        raise HTTPException(403, "Sotuvchi hisobini tasdiqlab boʻlmadi.", headers=HEADERS) from None
    except _UNAVAILABLE:
        raise HTTPException(503, "Soʻrovlarni oʻqib boʻlmadi.", headers=HEADERS) from None
    return _page("seller_callbacks.html", requests=requests, page=page, interactive=True,
                 labels=outcomes.LABELS, compare_key=page_stamp(requests))


async def record_outcome(subject, body):
    try:
        revision = await asyncio.to_thread(outcomes.record, subject, body.reference, body.revision, body.outcome)
    except PermissionError:
        raise HTTPException(403, "Sotuvchi hisobini tasdiqlab boʻlmadi.", headers=HEADERS) from None
    except outcomes.Stale:
        raise HTTPException(409, "Soʻrov oʻzgardi. Sahifani yangilang.", headers=HEADERS) from None
    except _UNAVAILABLE:
        raise HTTPException(503, "Natija tasdiqlanmadi. Sahifani yangilang.", headers=HEADERS) from None
    return JSONResponse({"saved": True, "revision": revision}, headers=HEADERS)


async def _check_mirror(phone, received):
    """Hold existing numbers for the owner. Never treat a match as proof of identity."""
    number = digits(phone)
    if not number or not runtime.enabled():
        raise RuntimeError("No phone coverage")
    store = await runtime.get_store()
    meta = await phone_guard.checkpoint(store)
    if meta is None or any(meta["cursor_" + kind] <= received for kind in phone_guard.KINDS):
        raise HTTPException(409, "CRM hali yangilanmadi. Sinxronlashdan soʻng sahifani yangilang.",
                            headers=HEADERS)
    contacts, deals = await phone_index(store, None)
    if meta != await phone_guard.checkpoint(store):
        raise HTTPException(409, "CRM oʻzgardi. Sahifani yangilang.", headers=HEADERS)
    if matching_ids(number, contacts) or matching_ids(number, deals):
        raise HTTPException(409, "Bu raqam CRMʼda bor. Biriktirishdan oldin mavjud mijozni tekshiring.",
                            headers=HEADERS)


async def update(receipt_id, body, actor):
    args = receipt_id, body.version, body.stamp
    try:
        if body.seller is not None:
            phone, received = await asyncio.to_thread(assignments.candidate, *args)
            await _check_mirror(phone, received)
        await asyncio.to_thread(assignments.change, *args, body.seller, actor)
    except assignments.Conflict:
        raise HTTPException(409, "Soʻrov yoki sotuvchi holati oʻzgardi. Sahifani yangilang.",
                            headers=HEADERS) from None
    except HTTPException:
        raise
    except _UNAVAILABLE:
        raise HTTPException(503, "Natija tasdiqlanmadi. Qayta urinishdan oldin sahifani yangilang.",
                            headers=HEADERS) from None
    return JSONResponse({"assigned": body.seller is not None, "version": body.version + 1}, headers=HEADERS)
