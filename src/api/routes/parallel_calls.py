"""Play one call recording from the deal card, never exposing where it is stored."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Annotated

import requests
from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import JSONResponse, Response

from src.api.rbac import Permission, Principal, require_any_permission
from src.services.call_analytics.recording_recovery import _trusted_link
from src.services.core.crm.parallel import runtime
from src.services.core.crm.parallel.remote import CALL_TYPES, RemoteMissing

logger = logging.getLogger(__name__)
router = APIRouter()
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
MAX_BYTES = 30 * 1024 * 1024
PLACEHOLDER_BYTES = 60027  # Moizvonki answers with this stub when the audio is gone.
_RANGE = re.compile(r"bytes=(\d{1,12}-\d{0,12}|-\d{1,12})")
_CONTENT_RANGE = re.compile(r"bytes (?:\d+-\d+|\*)/(\d+)")
EntityId = Annotated[int, Path(gt=0, le=2**63 - 1)]
MISSING = "Bu qoʻngʻiroqning yozuvi yoʻq."
BUSY = "Yozuvni hozir olib boʻlmadi. Birozdan keyin qayta bosing."

call_access = require_any_permission(Permission.CALL_READ_ALL, Permission.CALL_READ_OWN)
text_access = require_any_permission(Permission.TRANSCRIPT_READ_ALL, Permission.TRANSCRIPT_READ_OWN)


def _host():
    from src.settings import settings
    return (settings.MOIZVONKI_DOMAIN or "").strip().lower().removeprefix("https://").rstrip("/")


async def _call(lead_id, note_id, principal):
    """The live note decides: a reassigned deal or a foreign note yields nothing."""
    await runtime.owned_lead(await runtime.get_store(), lead_id, principal)
    scope = runtime.seller_scope(principal)
    remote = runtime.get_remote()
    try:
        if scope is not None and not runtime.visible_to(await remote.lead(lead_id), scope):
            raise HTTPException(404, "Bitim topilmadi", headers=HEADERS)
        note = await remote.request("get", f"/api/v4/leads/{lead_id}/notes/{note_id}")
    except HTTPException:
        raise
    except RemoteMissing as exc:
        raise HTTPException(404, MISSING, headers=HEADERS) from exc
    except Exception as exc:
        raise HTTPException(503, BUSY, headers=HEADERS) from exc
    params = note.get("params")
    if (note.get("id") != note_id or note.get("entity_id") != lead_id
            or note.get("note_type") not in CALL_TYPES or not isinstance(params, dict)):
        raise HTTPException(404, MISSING, headers=HEADERS)
    return params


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
                    principal: Principal = call_access):
    link = _trusted((await _call(lead_id, note_id, principal)).get("link"))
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
async def transcript(lead_id: EntityId, note_id: EntityId, principal: Principal = text_access):
    """Only a text Oisha already has. Nothing is transcribed here."""
    from src.database_pool import db_pool
    # The call analyzer stores its row under the telephony ID, else the note ID.
    call_id = str((await _call(lead_id, note_id, principal)).get("uniq") or note_id)
    try:
        rows = await db_pool.execute(
            "SELECT transcript FROM call_analyses WHERE call_id = ? AND lead_id = ? "
            "AND transcript IS NOT NULL AND transcript != '' LIMIT 1", [call_id, lead_id])
    except Exception as exc:
        logger.warning("CRM call transcript unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Matnni hozir olib boʻlmadi. Birozdan keyin qayta bosing.",
                            headers=HEADERS) from exc
    if not rows:
        raise HTTPException(404, "Bu qoʻngʻiroqning matni yoʻq.", headers=HEADERS)
    return JSONResponse({"text": rows[0]["transcript"]}, headers=HEADERS)
