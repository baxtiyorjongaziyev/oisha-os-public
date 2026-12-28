"""Create a single project and its income backlink, or reuse an unambiguous project."""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from src.services.core.airtable_config import airtable_request_headers
from src.services.core.finance import payment_record as pr
from src.services.core.finance import price_store, project_intake
from src.services.core.finance.project_intake import Draft
from src.settings import settings

logger = logging.getLogger(__name__)
_REJECTED = {400, 401, 403, 404, 405, 413, 415, 422, 429}


async def _lookup(draft: Draft, tx: str) -> tuple[str, dict | None]:
    rows = await price_store.catalogue()
    choice = project_intake.decide(draft, rows)
    if choice == "ask":
        return "ask", None
    # Never link the same transaction to another project if the catalogue already shows a backlink.
    if any(tx in (row["fields"].get(price_store.TXS) or []) and row["id"] != choice for row in rows):
        return "ask", None
    if choice == "create":
        return choice, None
    match = [row for row in rows if row["id"] == choice]
    if not price_store._valid_id(choice) or len(match) != 1:
        return "ask", None
    return choice, match[0]


async def _verified(draft: Draft, tx: str, fields: dict, returned_id: str | None) -> dict | None:
    choice, row = await _lookup(draft, tx)
    if not row or (returned_id is not None and returned_id != choice):
        return None
    if any(row["fields"].get(key) != value for key, value in fields.items()):
        return None
    return row


async def ensure_project(
    draft: Draft, tx: str, db: Any, still_open: Callable[[], Awaitable[bool]],
) -> dict | None:
    """Reserve one create attempt per project, even for concurrent payments or restarts."""
    if not price_store._valid_id(tx) or not price_store._valid_id(draft.seller):
        return None
    choice, existing = await _lookup(draft, tx)
    if choice != "create":
        return existing

    job = "project_create:" + hashlib.sha256(draft.key.encode()).hexdigest()
    if not await db.claim_job_run(job, "once"):
        return (await _lookup(draft, tx))[1]

    tx_job = f"income_create:{tx}"
    keep_claim = reserved = False
    try:
        choice, existing = await _lookup(draft, tx)
        if choice != "create":
            return existing
        # A second reply can name a different project after a lost HTTP response.
        reserved = await db.claim_job_run(tx_job, "once")
        if not reserved:
            return None
        fields = {
            price_store.NAME: draft.title,
            price_store.SERVICES: [draft.service],
            price_store.SELLER: [draft.seller],
            price_store.TXS: [tx],
        }
        url = f"https://api.airtable.com/v0/{settings.AIRTABLE_BASE_ID}/{pr.PROJ_TABLE}"
        returned_id = None
        async with httpx.AsyncClient(timeout=15, headers=airtable_request_headers()) as client:
            if not await still_open():
                return None
            # After dispatch, only a definitive rejection permits another create.
            keep_claim = True
            try:
                result = await client.post(url, json={"fields": fields})
                if result.status_code in _REJECTED:
                    keep_claim = False
                    logger.warning("[PROJECT-CREATE] request rejected: %d", result.status_code)
                    return None
                if result.is_success:
                    data = result.json()
                    returned_id = data.get("id") if isinstance(data, dict) else None
            except (httpx.RequestError, TimeoutError, ValueError) as exc:
                logger.warning("[PROJECT-CREATE] uncertain delivery: %s", type(exc).__name__)
        return await _verified(draft, tx, fields, returned_id)
    finally:
        if not keep_claim:
            await db.release_job_run(job, "once")
            if reserved:
                await db.release_job_run(tx_job, "once")
