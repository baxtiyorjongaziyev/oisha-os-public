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
_WEIGHT = re.compile(r"q\s*=\s*(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", re.IGNORECASE)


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


def _accepts_gzip(request: Request) -> bool:
    """Honor explicit gzip weights before wildcard weights (RFC 9110, 12.5.3)."""
    qualities: dict[str, float] = {}
    for item in ",".join(request.headers.getlist("accept-encoding")).split(","):
        coding, separator, parameters = item.partition(";")
        coding = coding.strip().lower()
        if coding not in {"gzip", "*"}:
            continue
        quality = 1.0
        if separator:
            weight = _WEIGHT.fullmatch(parameters.strip())
            quality = float(weight[1]) if weight else 0.0
        # Invalid or conflicting duplicate entries must not override a refusal.
        qualities[coding] = min(qualities.get(coding, 1.0), quality)
    return qualities.get("gzip", qualities.get("*", 0.0)) > 0


def packed_json(request: Request, content, headers) -> JSONResponse:
    response = JSONResponse(content, headers={**headers, "Vary": "Accept-Encoding"})
    if _accepts_gzip(request):
        response.body = gzip.compress(response.body, compresslevel=5)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(response.body))
    return response
