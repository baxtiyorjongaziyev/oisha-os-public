"""Play one call recording from the deal card, never exposing where it is stored."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Annotated

import requests
from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, Response

from src.api.rbac import Permission, Principal, require_any_permission
from src.services.call_analytics.recording_recovery import _trusted_link
from src.services.core.crm.parallel import runtime
from src.services.core.crm.parallel.remote import CALL_TYPES, RemoteMissing, safe_note

logger = logging.getLogger(__name__)
router = APIRouter()
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
MAX_BYTES = 30 * 1024 * 1024
MAX_CONTACTS = 5
PLACEHOLDER_BYTES = 60027  # Moizvonki answers with this stub when the audio is gone.
_RANGE = re.compile(r"bytes=(\d{1,12}-\d{0,12}|-\d{1,12})")
_CONTENT_RANGE = re.compile(r"bytes (?:\d+-\d+|\*)/(\d+)")
EntityId = Annotated[int, Path(gt=0, le=2**63 - 1)]
ContactId = Annotated[int | None, Query(gt=0, le=2**63 - 1)]
MISSING = "Bu qoʻngʻiroqning yozuvi yoʻq."
BUSY = "Yozuvni hozir olib boʻlmadi. Birozdan keyin qayta bosing."

call_access = require_any_permission(Permission.CALL_READ_ALL, Permission.CALL_READ_OWN)
text_access = require_any_permission(Permission.TRANSCRIPT_READ_ALL, Permission.TRANSCRIPT_READ_OWN)


def _host():
    from src.settings import settings
    return (settings.MOIZVONKI_DOMAIN or "").strip().lower().removeprefix("https://").rstrip("/")


async def _live(lead_id, principal, use):
    """Run one amoCRM read for a deal the caller may still see right now."""
    await runtime.owned_lead(await runtime.get_store(), lead_id, principal)
    scope = runtime.seller_scope(principal)
    remote = runtime.get_remote()
    try:
        # A deal reassigned or a contact detached since the last pull counts at once.
        lead = await remote.lead(lead_id)
        if not runtime.visible_to(lead, scope):
            raise HTTPException(404, "Bitim topilmadi", headers=HEADERS)
        contacts = (lead.get("_embedded") or {}).get("contacts") or []
        return await use(remote, [c["id"] for c in contacts if isinstance(c, dict) and type(c.get("id")) is int])
    except HTTPException:
        raise
    except RemoteMissing as exc:
        raise HTTPException(404, MISSING, headers=HEADERS) from exc
    except Exception as exc:
        raise HTTPException(503, BUSY, headers=HEADERS) from exc


async def _call(lead_id, note_id, contact_id, principal):
    """The live note decides. Telephony writes most calls on the contact, not on the deal."""
    async def read(remote, contacts):
        if contact_id is not None and contact_id not in contacts:
            raise HTTPException(404, MISSING, headers=HEADERS)
        owner = f"leads/{lead_id}" if contact_id is None else f"contacts/{contact_id}"
        return await remote.request("get", f"/api/v4/{owner}/notes/{note_id}")
    note = await _live(lead_id, principal, read)
    params = note.get("params")
    if (note.get("id") != note_id or note.get("entity_id") != (contact_id or lead_id)
            or note.get("note_type") not in CALL_TYPES or not isinstance(params, dict)):
        raise HTTPException(404, MISSING, headers=HEADERS)
    return params


def _same_call(note):
    return note.get("note_type"), note.get("created_at"), (note.get("params") or {}).get("duration")


@router.get("/leads/{lead_id}/calls")
async def contact_calls(lead_id: EntityId, principal: Principal = call_access):
    """Latest calls kept on the deal's contacts, without the ones the deal already shows."""
    from src.api.crm.routes.parallel_crm import public_note

    async def read(remote, contacts):
        rows = []
        for contact in contacts[:MAX_CONTACTS]:
            data = await remote.request("get", f"/api/v4/contacts/{contact}/notes", params={
                "filter[note_type][]": sorted(CALL_TYPES), "order[updated_at]": "desc", "limit": 50})
            found = (data.get("_embedded") or {}).get("notes") or []
            rows += [note for note in found if note.get("entity_id") == contact
                     and note.get("note_type") in CALL_TYPES]
        return rows
    rows = await _live(lead_id, principal, read)
    store = await runtime.get_store()
    shown = {_same_call(note) for note in await store.notes_for(lead_id)}
    calls, seen = [], set()
    for note in rows:
        # Two contacts of one deal can carry the same telephony call.
        unique = (note.get("params") or {}).get("uniq") or ("note", note.get("id"))
        if unique in seen or _same_call(note) in shown:
            continue
        seen.add(unique)
        calls.append({**public_note(safe_note(note)), "contact_id": note["entity_id"]})
    return JSONResponse({"calls": calls}, headers=HEADERS)


def _trusted(link):
    if not link:
        raise HTTPException(404, MISSING, headers=HEADERS)
    host = _host()
    if not host or not _trusted_link(link, host):
        logger.warning("CRM call recording refused: untrusted address")
        raise HTTPException(404, "Yozuv notanish manzilda turibdi, shuning uchun ochilmadi.", headers=HEADERS)
    return link


def _fetch(url, byte_range):
    """Read at most MAX_BYTES. Redirects are refused, so the host check stays valid."""
    headers = {"Accept-Encoding": "identity", **({"Range": byte_range} if byte_range else {})}
    with requests.get(url, headers=headers, allow_redirects=False, timeout=(5, 20), stream=True) as got:
        if got.status_code == 416:
            return 416, b"", "", got.headers.get("Content-Range", "")
        mime = got.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if mime == "application/octet-stream":
            mime = "audio/mpeg"
        if got.status_code not in (200, 206) or not re.fullmatch(r"audio/[a-z0-9.+-]+", mime):
            # A sign-in page, a removed file and a redirect all mean "no audio here".
            return (503 if got.status_code >= 500 or got.status_code == 429 else 404), b"", "", ""
        body = bytearray()
        for chunk in got.iter_content(65536):
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                return 413, b"", "", ""
        content_range = got.headers.get("Content-Range", "") if got.status_code == 206 else ""
        match = _CONTENT_RANGE.fullmatch(content_range)
        if got.status_code == 206 and not match:
            return 503, b"", "", ""
        if not body or (int(match[1]) if match else len(body)) == PLACEHOLDER_BYTES:
            return 404, b"", "", ""
        return got.status_code, bytes(body), mime, content_range


@router.get("/leads/{lead_id}/calls/{note_id}/recording")
async def recording(request: Request, lead_id: EntityId, note_id: EntityId,
                    contact: ContactId = None, principal: Principal = call_access):
    link = _trusted((await _call(lead_id, note_id, contact, principal)).get("link"))
    wanted = request.headers.get("range", "")
    try:
        status, body, mime, content_range = await asyncio.to_thread(
            _fetch, link, wanted if _RANGE.fullmatch(wanted) else "")
    except requests.RequestException as exc:
        # The exception text holds the address, so only its type is logged.
        logger.warning("CRM call recording unavailable: %s", type(exc).__name__)
        raise HTTPException(503, BUSY, headers=HEADERS) from None
    if status == 416:
        extra = {"Content-Range": content_range} if _CONTENT_RANGE.fullmatch(content_range) else {}
        return Response(status_code=416, headers={**HEADERS, **extra})
    if status not in (200, 206):
        detail = {404: MISSING, 413: "Yozuv juda katta, uni amoCRMʼda tinglang."}.get(status, BUSY)
        raise HTTPException(status, detail, headers=HEADERS)
    ranges = {"Content-Range": content_range} if content_range else {}
    return Response(body, status, media_type=mime,
                    headers={**HEADERS, "Accept-Ranges": "bytes", "Content-Disposition": "inline", **ranges})


@router.get("/leads/{lead_id}/calls/{note_id}/transcript")
async def transcript(lead_id: EntityId, note_id: EntityId,
                     contact: ContactId = None, principal: Principal = text_access):
    """Only a text Oisha already has. Nothing is transcribed here."""
    from src.database_pool import db_pool
    # The call analyzer stores its row under the telephony ID, else the note ID.
    call_id = str((await _call(lead_id, note_id, contact, principal)).get("uniq") or note_id)
    try:
        rows = await db_pool.execute(
            "SELECT transcript FROM call_analyses WHERE call_id = ? "
            "AND transcript IS NOT NULL AND transcript != '' LIMIT 1", [call_id])
    except Exception as exc:
        logger.warning("CRM call transcript unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Matnni hozir olib boʻlmadi. Birozdan keyin qayta bosing.",
                            headers=HEADERS) from exc
    if not rows:
        raise HTTPException(404, "Bu qoʻngʻiroqning matni yoʻq.", headers=HEADERS)
    return JSONResponse({"text": rows[0]["transcript"]}, headers=HEADERS)
