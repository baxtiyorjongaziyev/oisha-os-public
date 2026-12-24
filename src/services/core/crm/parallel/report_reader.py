"""Pace the standalone mirror reports without delaying webhook intake or CRM writes."""
from __future__ import annotations

import asyncio
import time

from .remote import RemoteUnavailable

# A full server scan succeeded with this gap between responses and the next GET.
_PAGE_GAP = 1.15
_COOLDOWN = 45
# Leave three minutes of the 900s systemd window for cleanup and report delivery.
_SCAN_BUDGET = 720
_LIMITED = "amocrm_http_429"
_EXPIRED = "report_time_limit"


class ReportReader:
    """One sequential account check and paginated scan, with one shared cooldown."""

    def __init__(self, remote, *, clock=time.monotonic, sleep=None, budget=_SCAN_BUDGET):
        self._remote = remote
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._next = clock()
        self._deadline = self._next + budget
        self._retried = False
        self._stopped = None

    async def account(self):
        return await self._read(self._remote.account)

    async def page(self, kind, page, start, end):
        return await self._read(self._remote.page, kind, page, start, end)

    def _stop(self, reason):
        # reconcile iterates over every kind. Do not send another request after a stop.
        self._stopped = reason
        raise RemoteUnavailable(reason) from None

    async def _attempt(self, operation, args):
        if self._stopped:
            self._stop(self._stopped)
        if self._next >= self._deadline:
            self._stop(_EXPIRED)
        delay = self._next - self._clock()
        if delay > 0:
            await self._sleep(delay)
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            self._stop(_EXPIRED)
        try:
            return await asyncio.wait_for(operation(*args), timeout=remaining)
        except asyncio.TimeoutError:
            self._stop(_EXPIRED)
        finally:
            self._next = self._clock() + _PAGE_GAP

    async def _read(self, operation, *args):
        while True:
            try:
                return await self._attempt(operation, args)
            except RemoteUnavailable as exc:
                if str(exc) != _LIMITED or self._stopped:
                    raise
                if self._retried:
                    self._stop(_LIMITED)
                seconds = _COOLDOWN if exc.retry_after is None else exc.retry_after
                self._next = max(self._next, self._clock() + seconds)
                if self._next >= self._deadline:
                    self._stop(_LIMITED)
                self._retried = True
