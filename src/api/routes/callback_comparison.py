"""Explicit, read-only comparison of a visible request page against one local CRM snapshot."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api.crm_phone_check import can_open_inbox
from src.api.rbac import Role
from src.services.core.crm.parallel import duplicates, phone_guard, runtime
from src.services.core.crm.seller_field import SELLER_FIELD_ID
from src.services.core.leads import callback_assignments, callback_receipts

_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    page: int = Field(default=1, ge=1, le=100000)
    before: int | None = Field(default=None, ge=1, le=2**63-1)
    related: int | None = Field(default=None, ge=1, le=2**63-1)


class Changed(Exception):
    """Do not distinguish foreign, revoked or reordered pages."""


def page_stamp(view):
    if not view or not view["items"]:
        return None
    rows = [(row.get("reference") or row.get("stamp"), row.get("version"), row["phone"], row["compare_after"])
            for row in view["items"]]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _visible(principal, body):
    if can_open_inbox(principal) and body.before is None and body.related is None:
        enum = runtime.seller_scope(principal)
        if type(enum) is not int or enum <= 0:
            raise PermissionError
        scope = (SELLER_FIELD_ID, enum)
        view = callback_assignments.inbox(principal.subject, body.page)
    elif (principal.role is Role.OWNER and principal.auth_type in ("session", "trusted_proxy")
          and not principal.path_prefix and body.page == 1 and runtime.seller_scope(principal) is None):
        scope = None
        view = callback_receipts.review(body.before, related=body.related)
    else:
        raise PermissionError
    if page_stamp(view) != body.reference:
        raise Changed
    return scope, view["items"]


def matching_ids(number, index):
    """A single entity can carry both legacy and international spellings of one number."""
    return set().union(*(index.get(alias, ()) for alias in callback_receipts.phone_variants(number)))


def _summary(row, through, contacts, deals):
    number = duplicates.digits(row["phone"])
    if not number or row["compare_after"] >= through:
        return None
    # Scope was applied in the mirror SQL, before either count was calculated.
    return {"contacts": len(matching_ids(number, contacts)), "open": len(matching_ids(number, deals))}


async def _compare(principal, body):
    scope, items = await asyncio.to_thread(_visible, principal, body)
    if not runtime.enabled() or runtime.storage_status() != "local_mirror":
        raise RuntimeError("Local mirror unavailable")
    store = await runtime.get_store()
    meta = await phone_guard.checkpoint(store)
    if meta is None:
        raise RuntimeError("Incomplete phone coverage")
    through = min(meta["cursor_" + kind] for kind in phone_guard.KINDS)
    if any(item["compare_after"] < through for item in items):
        contacts, deals = await duplicates.phone_index(store, scope)
    else:
        contacts, deals = {}, {}
    if meta != await phone_guard.checkpoint(store):
        raise RuntimeError("CRM snapshot changed")
    # Local receipt ownership can change while reading the mirror.
    current_scope, _ = await asyncio.to_thread(_visible, principal, body)
    if current_scope != scope:
        raise Changed
    return {"through": callback_receipts.format_time(through),
            "rows": [_summary(item, through, contacts, deals) for item in items]}


async def compare(principal, body):
    try:
        data = await asyncio.wait_for(_compare(principal, body), timeout=15)
    except Changed:
        raise HTTPException(409, "Soʻrovlar oʻzgardi. Sahifani yangilang.", headers=_HEADERS) from None
    except PermissionError:
        raise HTTPException(403, "Soʻrovlarni koʻrish huquqi tasdiqlanmadi.", headers=_HEADERS) from None
    except HTTPException as exc:
        if exc.status_code == 403:
            raise HTTPException(403, "Ruxsat tasdiqlanmadi.", headers=_HEADERS) from None
        raise HTTPException(503, "CRM bilan solishtirib boʻlmadi.", headers=_HEADERS) from None
    except (OSError, sqlite3.Error, ValueError, RuntimeError, LookupError, TypeError, OverflowError, AttributeError):
        raise HTTPException(503, "CRM bilan solishtirib boʻlmadi.", headers=_HEADERS) from None
    return JSONResponse(data, headers=_HEADERS)
