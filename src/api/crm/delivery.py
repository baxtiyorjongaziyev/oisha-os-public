"""Fewer and smaller responses for the CRM pages: cached scripts, compressed board data."""
from __future__ import annotations

import gzip
import hashlib
import re
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse

_TEMPLATES = Path(__file__).resolve().parent / "templates"
_REFERENCE = re.compile(r'(?<=")/api/crm/parallel/assets/([\w.]+)(?=")')


def asset_version(name: str) -> str:
    return hashlib.sha256((_TEMPLATES / name).read_bytes()).hexdigest()[:16]


def versioned(page: str) -> str:
    """The page itself is never stored, so a changed file always gets a new address."""
    return _REFERENCE.sub(lambda ref: f"{ref[0]}?v={asset_version(ref[1])}", page)


def asset_cache(name: str, version: str | None) -> dict[str, str]:
    """Only an exact version may be kept. An old address must not pin newer content."""
    if version and version == asset_version(name):
        return {"Cache-Control": "private, max-age=31536000, immutable"}
    return {}


def packed_json(request: Request, content, headers) -> JSONResponse:
    response = JSONResponse(content, headers={**headers, "Vary": "Accept-Encoding"})
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        response.body = gzip.compress(response.body, compresslevel=5)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(response.body))
    return response
