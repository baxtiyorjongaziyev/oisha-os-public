"""Browser origins and destinations. Access to each page is checked again after login."""
from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.requests import HTTPConnection
from starlette.responses import RedirectResponse

from src.api.rbac import ROLE_PERMISSIONS, Permission, Role

BOARD = "/api/crm/parallel/console"
CHECKS = "/api/crm/parallel/checks"
TASKS = "/api/crm/parallel/tasks"
CALLBACKS = "/api/crm/parallel/callbacks"
INBOX = "/api/crm/parallel/my-callbacks"
CONSOLE = "/metasell-console"
# Pages of apps/web; its proxy.ts sends visitors without a session to login.
WEB_PAGES = (
    "/dashboards/home", "/crm", "/finance", "/tasks", "/chat", "/analytics", "/daily-summary",
    "/calls", "/alerts", "/lead-summaries", "/settings",
)
CRM_PAGES = {
    BOARD: BOARD, CHECKS: CHECKS, TASKS: TASKS, CALLBACKS: CALLBACKS, INBOX: INBOX, CONSOLE: CONSOLE,
}


def same_origin(request: Request):
    origin = request.headers.get("origin")
    # Browser cookie and proxy identities both need CSRF protection.
    if request.headers.get("x-oisha-crm") != "1":
        raise HTTPException(403, "CRM request header required")
    if origin:
        parsed = urlsplit(origin)
        if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
            raise HTTPException(403, "Cross-origin operation denied")
    elif not request.headers.get("authorization"):
        raise HTTPException(403, "Origin header required")


def login_redirect(connection: HTTPConnection) -> RedirectResponse | None:
    path = CRM_PAGES.get(connection.scope["path"])
    if not path or connection.scope["method"] != "GET":
        return None
    headers = connection.headers
    if "authorization" in headers or "x-oisha-authenticated-user" in headers:
        return None
    if headers.get("sec-fetch-mode", "navigate") != "navigate":
        return None
    if headers.get("sec-fetch-dest", "document") != "document":
        return None
    accepts = {entry.strip().lower() for entry in headers.get("accept", "").split(",")}
    if "text/html" not in accepts:
        return None
    return RedirectResponse(
        "/api/auth/telegram/login?next=" + path,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def otp_destination(requested: str | None, role: str | None) -> str | None:
    """Bot-issued codes carry generic dashboard defaults, unlike browser login states."""
    if requested == INBOX and role == Role.SELLER:
        return INBOX
    if requested == CALLBACKS and role == Role.OWNER:
        return CALLBACKS
    if requested in (BOARD, CONSOLE, *WEB_PAGES):
        try:
            permissions = ROLE_PERMISSIONS[Role(role)]
        except (ValueError, KeyError):
            return None
        if Permission.LEAD_READ_ALL in permissions:
            return requested
        if requested == BOARD and Permission.LEAD_READ_ASSIGNED in permissions:
            return BOARD
    return None
