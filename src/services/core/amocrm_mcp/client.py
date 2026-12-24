"""amoCRM access for the MCP server.

Reads use GET; writes use POST/PATCH. Each method has its own path allowlist,
and DELETE is never allowed. Token
loading and refresh reuse the shared ``AmoCRMSync`` client (same token file,
same refresh lock), so tokens never leave the server.

amoCRM allows ~7 requests/second per account and the rest of oisha-os already
uses that budget, so this client stays well below it: a process-wide limiter
spaces requests out and a 429 puts every caller into a cooldown that honours
``Retry-After``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import re
import time
from typing import Any, Callable, Dict, Optional

import requests

logger = logging.getLogger(__name__)

# GET-only allowlist. Anything else is refused before a request is made.
_ALLOWED_PATHS = (
    re.compile(r"^/api/v4/leads$"),
    re.compile(r"^/api/v4/leads/\d+$"),
    re.compile(r"^/api/v4/leads/\d+/notes$"),
    re.compile(r"^/api/v4/leads/pipelines$"),
    re.compile(r"^/api/v4/leads/unsorted$"),
    re.compile(r"^/api/v4/leads/custom_fields$"),
    re.compile(r"^/api/v4/contacts$"),
    re.compile(r"^/api/v4/contacts/\d+$"),
    re.compile(r"^/api/v4/tasks$"),
    re.compile(r"^/api/v4/users$"),
)


# Write allowlist per method. No DELETE anywhere.
_WRITE_PATHS = {
    "PATCH": (
        re.compile(r"^/api/v4/leads/\d+$"),
        re.compile(r"^/api/v4/contacts/\d+$"),
        re.compile(r"^/api/v4/tasks/\d+$"),
    ),
    "POST": (
        re.compile(r"^/api/v4/contacts$"),
        re.compile(r"^/api/v4/leads/\d+/notes$"),
        re.compile(r"^/api/v4/contacts/\d+/notes$"),
        re.compile(r"^/api/v4/tasks$"),
    ),
}


def write_allowed(method: str, path: str) -> bool:
    return any(p.match(path) for p in _WRITE_PATHS.get(method.upper(), ()))


class AmoReadError(RuntimeError):
    """Raised when amoCRM cannot answer; message is safe to show to the client.

    ``status`` is the HTTP status, 0 when no answer came: a 4xx means nothing was done.
    """

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def path_allowed(path: str) -> bool:
    return any(p.match(path) for p in _ALLOWED_PATHS)


class RateLimiter:
    """Spaces calls ``min_interval`` apart and supports a shared cooldown."""

    def __init__(self, min_interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_at = 0.0
        self._cooldown_until = 0.0

    def cooldown(self, seconds: float) -> None:
        self._cooldown_until = max(self._cooldown_until, self._clock() + seconds)

    async def wait(self) -> None:
        async with self._lock:
            # Re-check after each sleep: a 429 seen by another caller may have
            # pushed the cooldown further while we were waiting.
            while True:
                now = self._clock()
                start = max(now, self._next_at, self._cooldown_until)
                if start <= now:
                    break
                await self._sleep(start - now)
            self._next_at = self._clock() + self.min_interval


def _retry_after(response: Any, default: float) -> float:
    raw = (getattr(response, "headers", None) or {}).get("Retry-After")
    if raw is None:
        return default
    try:
        return max(1.0, min(float(raw), 60.0))
    except (TypeError, ValueError):
        pass
    try:
        dt = parsedate_to_datetime(str(raw))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delay = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(1.0, min(delay, 60.0))
    except (TypeError, ValueError, OverflowError):
        return default


class NoContent(dict):
    """An empty mapping backed by HTTP 204, distinct from a malformed JSON page."""


class ReadOnlyAmoClient:
    def __init__(self, amo: Any = None, *, min_interval: float = 0.5,
                 max_retries: int = 3, http_get: Callable[..., Any] = requests.get,
                 limiter: Optional[RateLimiter] = None,
                 http_write: Optional[Callable[[str], Callable[..., Any]]] = None) -> None:
        if amo is None:
            from src.services.core.crm.amocrm.sync import AmoCRMSync

            amo = AmoCRMSync()
        self._amo = amo
        self._get = http_get
        self._write = http_write
        self._max_retries = max_retries
        self.limiter = limiter or RateLimiter(min_interval)

    @property
    def amo(self) -> Any:
        return self._amo

    async def get(self, path: str, params: Any = None) -> Dict[str, Any]:
        if not path_allowed(path):
            raise AmoReadError("path not allowed")
        return await self._send(self._get, path, params=params, idempotent=True)

    async def write(self, method: str, path: str, payload: Any) -> Dict[str, Any]:
        method = method.upper()
        if not write_allowed(method, path):
            raise AmoReadError("write path not allowed")
        fn = getattr(requests, method.lower()) if self._write is None else self._write(method)
        # POST is not idempotent: retry it only on 429 (amoCRM did not process it).
        return await self._send(fn, path, json=payload, idempotent=method == "PATCH")

    async def _send(self, fn: Callable[..., Any], path: str, *, params: Any = None,
                    json: Any = None, idempotent: bool) -> Dict[str, Any]:
        if getattr(self._amo, "is_auth_blocked", lambda: False)():
            raise AmoReadError("amoCRM auth temporarily blocked")
        url = f"{self._amo.base_url}{path}"
        refreshed = False
        attempt = 0
        while True:
            await self.limiter.wait()
            try:
                kwargs: Dict[str, Any] = {"timeout": 30}
                if params is not None:
                    kwargs["params"] = params
                if json is not None:
                    kwargs["json"] = json
                response = await self._amo._request_with_auth(fn, url, **kwargs)
            except requests.RequestException as exc:
                if idempotent and attempt < self._max_retries:
                    self.limiter.cooldown(1.0 * (2 ** attempt))
                    attempt += 1
                    continue
                raise AmoReadError(f"amoCRM unreachable ({type(exc).__name__})") from exc
            status = response.status_code
            if status == 204:
                return NoContent()
            if status in (200, 201, 202):
                try:
                    return response.json()
                except ValueError:
                    if status == 202:
                        return NoContent()  # bot ishga tushirish buyrugʻi qabul qilindi, javobi boʻsh
                    raise
            if status == 401 and not refreshed:
                refreshed = True
                if await asyncio.to_thread(self._amo.refresh_token):
                    continue
                raise AmoReadError("amoCRM unauthorized", status)
            if status == 429 and attempt < self._max_retries:
                delay = _retry_after(response, 2.0 * (2 ** attempt))
                logger.warning("[AMOCRM_MCP] 429, cooling down %.1fs", delay)
                self.limiter.cooldown(delay)
                attempt += 1
                continue
            if status >= 500 and idempotent and attempt < self._max_retries:
                self.limiter.cooldown(1.0 * (2 ** attempt))
                attempt += 1
                continue
            if status == 404:
                raise AmoReadError("not found", status)
            if status == 400:
                raise AmoReadError(f"amoCRM rejected the request: {_short_error(response)}", status)
            raise AmoReadError(f"amoCRM HTTP {status}", status)


def _short_error(response: Any) -> str:
    try:
        body = response.json()
    except Exception:
        return "bad request"
    details = body.get("validation-errors") or body.get("detail") or body.get("title")
    return str(details)[:300]
