"""Browser-only sign-in and password management pages."""
from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from src.api.crm.navigation import BOARD

_TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).with_name("templates")),
    autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True,
)


def wants_html(request: Request) -> bool:
    """Only render forms for HTML clients. Preserve the default JSON API."""
    return any(
        item.partition(";")[0].strip().lower() == "text/html"
        for item in request.headers.get("accept", "").split(",")
    )


def login_response(template: str, *, status: int = 200, background=None, **values) -> HTMLResponse:
    nonce = secrets.token_urlsafe(24)
    page = _TEMPLATES.get_template(template).render(nonce=nonce, board=BOARD, **values)
    csp = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    return HTMLResponse(page, status_code=status, background=background, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Content-Security-Policy": csp,
    })
