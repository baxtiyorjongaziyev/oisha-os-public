"""Meta-only CRM recovery. No generic retry of a possibly completed remote write."""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3

from ..amocrm_mcp.client import NoContent, ReadOnlyAmoClient
from ..crm.amocrm import phone_lookup
from ..crm.parallel.intake import observe_rejection
from ..crm.parallel.read_guard import ReadsBlocked
from ..crm.phone_blacklist import is_excluded_phone
from ..leads.hunter import (
    DUPLICATE,
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
    SENT,
    WriteResult,
    normalize_phone,
)
from . import leadgen_phone, leadgen_receipts as journal
from .leadgen_custom_fields import FIELD_META_LEAD_ID

logger = logging.getLogger(__name__)


class Unconfirmed(RuntimeError):
    """A remote mutation may have succeeded. Reconcile it on the next poll."""


class MirrorHold(RuntimeError):
    """No new POST is allowed for this step. Keep any previous receipt intact."""


async def _guard(mid, phase, phone, *, contact_id=None, active=None):
    from ..leads.meta_phone import check

    problem = await check(phone, external_id="leadgen:" + mid, recovery=True,
                          contact_id=contact_id, active=active)
    if problem:
        # Pin even the first hold to this path. A quota reset must not bypass
        # a conflicting single alias through the general Hunter entry point.
        if phase is None:
            await _advance(mid, None, "ready")
        raise MirrorHold(problem)


def _require(ok):
    if not ok:
        raise Unconfirmed


def _quota(exc):
    return isinstance(exc, ReadsBlocked) or any(marker in str(exc).lower() for marker in (
        "reads are blocked", "sql read operations are forbidden",
        "writes are blocked", "sql write operations are forbidden",
    ))


async def submit_meta(writer, candidate):
    """Choose the path before the first CRM write. Resume local work even after quota reset."""
    mid = candidate.external_id.removeprefix("leadgen:")
    if not mid.isascii() or not mid.isdigit():
        return await writer.submit(candidate)
    prior = await asyncio.to_thread(journal.receipt, mid)
    if prior is None:
        try:
            await writer.pool.execute("SELECT 1")
            await writer.init()
        except Exception as exc:
            if not _quota(exc):
                raise
            logger.warning("Meta intake using local receipts during SQL quota block")
        else:
            return await writer.submit(candidate)

    phone = normalize_phone(candidate.phone)
    if not phone or is_excluded_phone(phone):
        if not phone and prior is None:
            try:
                await asyncio.to_thread(journal.record_missing_phone, mid)
            except (OSError, sqlite3.Error) as exc:
                logger.warning("Meta contact review unavailable: %s", type(exc).__name__)
        return WriteResult(False, "failed", error="no_contact_channel")
    try:
        with phone_lookup.checked_writes():
            return await _publish(writer.amocrm, candidate, mid, phone, prior)
    except MirrorHold as exc:
        logger.warning("Meta quota delivery held before CRM write: %s", exc)
        return WriteResult(False, "review", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - one unconfirmed event must not stop the form poll
        logger.warning("Meta quota delivery awaiting reconciliation: %s", type(exc).__name__)
        return WriteResult(False, "review", error="unconfirmed_delivery")


async def _pages(reader, route, params):
    kind = route.split("/")[-1]
    for page in range(1, 6):
        data = await reader.get(route, dict(params, page=page, limit=250))
        if isinstance(data, NoContent) and page == 1:
            return
        _require(isinstance(data, dict) and isinstance(data.get("_embedded"), dict))
        index = data.get("_page", page)
        _require(type(index) is int and index == page)
        rows = data["_embedded"].get(kind)
        links = data.get("_links", {})
        _require(isinstance(rows, list) and isinstance(links, dict))
        more = links.get("next")
        if more is not None:
            _require(isinstance(more, dict) and isinstance(more.get("href"), str) and more["href"].strip())
        _require(rows or (page == 1 and more is None))
        for row in rows:
            _require(isinstance(row, dict))
            yield row
        if more is None:
            return
    raise Unconfirmed


def _ids(fields):
    ids = []
    for field in fields or []:
        if field.get("field_id") == FIELD_META_LEAD_ID:
            for item in field["values"]:
                value = item["value"]
                _require(type(value) in (str, int))
                ids.append(str(value).strip(" "))  # Same rule as SQLite trim. Preserve leading zeros.
    return ids


async def _find(reader, mid):
    found = []
    async for row in _pages(reader, "/api/v4/leads", {"query": mid}):
        _require(type(row["id"]) is int and row["id"] > 0 and not row.get("is_deleted"))
        if mid in _ids(row.get("custom_fields_values")):
            found.append(row["id"])
    _require(len(found) <= 1)
    return found[0] if found else None


async def _verify(reader, lid, mid, phone, cid=None):
    row = await reader.get(f"/api/v4/leads/{lid}", {"with": "contacts"})
    _require(row["id"] == lid and not row.get("is_deleted"))
    _require(_ids(row["custom_fields_values"]) == [mid])
    linked = [c["id"] for c in row["_embedded"]["contacts"]]
    _require(len(linked) == 1 and (cid is None or linked == [cid]))
    await _verify_contact(reader, linked[0], phone)


async def _verify_contact(reader, cid, phone):
    _require(type(cid) is int and cid > 0)
    contact = await reader.get(f"/api/v4/contacts/{cid}")
    _require(type(contact["id"]) is int and contact["id"] == cid and not contact.get("is_deleted"))
    _require(any(leadgen_phone.canonical(v["value"]) == phone for f in contact["custom_fields_values"]
                 if f.get("field_code") == "PHONE" for v in f["values"]))


async def _advance(*args):
    await asyncio.to_thread(journal.advance, *args)


async def _contact(amo, mid, phone, name, phase, cid):
    contact = await asyncio.to_thread(phone_lookup.exact_contact, amo, phone)
    if contact:
        _require(cid is None or contact["id"] == cid)
        return contact["id"], phase
    _require(phase in (None, "ready"))
    await _guard(mid, phase, phone)
    await _advance(mid, phase, "contact_post")
    with observe_rejection() as outcome:
        cid = await asyncio.to_thread(amo.create_contact, name, phone)
    if not cid and outcome.get("rejected"):
        await _advance(mid, "contact_post", "ready")
    _require(type(cid) is int and cid > 0)
    await _advance(mid, "contact_post", "contact_ok", cid)
    return cid, "contact_ok"


async def _new(reader, amo, candidate, mid, phone, phase, cid):
    cid, phase = await _contact(amo, mid, phone, candidate.name, phase, cid)
    await _verify_contact(reader, cid, phone)
    await _guard(mid, phase, phone, contact_id=cid)
    await _advance(mid, phase, "deal_post", cid)
    with observe_rejection() as outcome:
        lid = await asyncio.to_thread(
            amo.create_lead_for_contact, contact_id=cid, lead_name=f"{candidate.name} ({phone})",
            pipeline_id=SALES_PIPELINE_ID, status_id=SALES_NEW_STATUS_ID,
            custom_fields=candidate.custom_fields, allow_field_fallback=False,
        )
    if not lid and outcome.get("rejected"):
        await _advance(mid, "deal_post", "contact_ok", cid)
    _require(type(lid) is int and lid > 0)
    await _advance(mid, "deal_post", "deal_ok", cid, lid)
    return cid, lid


async def _note(reader, amo, candidate, mid, lid, phase, *, active=None):
    route = f"/api/v4/leads/{lid}/notes"
    marker = re.compile(rf"(?m)^Leadgen ID: {re.escape(mid)}\s*$")
    async for row in _pages(reader, route, {}):
        if marker.search(str(row.get("params", {}).get("text", ""))):
            return
    _require(phase not in ("note_post", "repeat_post"))
    repeat = active is not None
    if repeat:
        await _guard(mid, phase, normalize_phone(candidate.phone), active=active)
    target = "repeat_post" if repeat else "note_post"
    await _advance(mid, phase, target, None, lid)
    title = "Yana murojaat" if repeat else "Manba"
    text = f"[Hunter] {title}: meta_lead_ads.\n{candidate.note}"
    with observe_rejection() as outcome:
        ok = await asyncio.to_thread(amo.add_lead_note, lid, text)
    if repeat and not ok and outcome.get("note_rejected"):
        await _advance(mid, target, "repeat_retry", None, lid)
    _require(ok)


async def _new_note(reader, amo, candidate, mid, lid, phase):
    # A new deal already has both identifiers. An optional note outage must not block delivery.
    try:
        await _note(reader, amo, candidate, mid, lid, phase)
    except journal.ReceiptConflict:
        raise
    except Exception as exc:  # noqa: BLE001 - preserve downstream delivery after CRM verification
        logger.warning("Verified Meta deal, creation note unconfirmed: %s", type(exc).__name__)


async def _publish(amo, candidate, mid, phone, prior):
    _require(_ids(candidate.custom_fields) == [mid])
    reader = ReadOnlyAmoClient(amo)
    phase, cid, lid = prior or (None, None, None)
    active = await asyncio.to_thread(phone_lookup.active_lead, amo, phone, None)
    if phase in ("repeat_post", "repeat_retry"):
        _require(active and active["id"] == lid)
        await _note(reader, amo, candidate, mid, lid, phase, active=active)
        return WriteResult(True, DUPLICATE, lid, replayed=True)
    lid = lid or await _find(reader, mid)
    if lid:
        await _verify(reader, lid, mid, phone, cid)
        if phase in ("deal_ok", "deal_post"):
            await _new_note(reader, amo, candidate, mid, lid, phase)
        return WriteResult(True, SENT, lid, replayed=True)

    _require(phase in (None, "contact_post", "contact_ok", "ready"))
    if active:
        _require(phase in (None, "ready"))
        lid = active["id"]
        await _note(reader, amo, candidate, mid, lid, phase, active=active)
        return WriteResult(True, DUPLICATE, lid)

    cid, lid = await _new(reader, amo, candidate, mid, phone, phase, cid)
    await _verify(reader, lid, mid, phone, cid)
    await _new_note(reader, amo, candidate, mid, lid, "deal_ok")
    return WriteResult(True, SENT, lid)
