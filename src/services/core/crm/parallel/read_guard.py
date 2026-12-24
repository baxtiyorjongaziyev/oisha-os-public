"""Pause new mirror work when the provider explicitly refuses SQL reads."""
from __future__ import annotations

import asyncio
import logging
import math
import time

from fastapi import HTTPException

logger = logging.getLogger(__name__)
BACKOFF_SECONDS = 300


class ReadsBlocked(HTTPException):
    def __init__(self, remaining):
        super().__init__(
            status_code=503,
            detail="Oisha CRM bazasini oʻqish vaqtincha bloklangan. Qayta yuborishdan avval amoCRMʼni tekshiring.",
            headers={"Cache-Control": "no-store", "X-Oisha-CRM-Reads": "blocked",
                     "Retry-After": str(max(1, math.ceil(remaining)))},
        )


class ReadGuard:
    """Per store. Never skip the final write or lease release of an in-flight operation."""

    def __init__(self, source="CRM"):
        self.source = source
        self._retry_at = None
        self._lock = asyncio.Lock()
        self._checked = False

    @property
    def state(self):
        if self._retry_at is not None:
            return "blocked"
        return "last_probe_ok" if self._checked else "unknown"

    def remaining(self):
        return max(0.0, (self._retry_at or 0) - time.monotonic())

    def observe_error(self, exc):
        message = str(exc).lower()
        if "reads are blocked" not in message and "sql read operations are forbidden" not in message:
            return
        if self._retry_at is None:
            logger.warning("%s database reads blocked. Pausing reads for this source.", self.source)
        self._retry_at = time.monotonic() + BACKOFF_SECONDS
        raise ReadsBlocked(BACKOFF_SECONDS) from None

    async def check(self, sql):
        """One cheap read before initialization and one per recovery window."""
        if self.state == "last_probe_ok":
            return
        async with self._lock:
            if self.state == "last_probe_ok":
                return
            if self.remaining():
                raise ReadsBlocked(self.remaining())
            previous = self._retry_at
            try:
                rows = await sql("SELECT 1 AS readable")
                if len(rows) != 1 or rows[0]["readable"] != 1:
                    raise RuntimeError("CRM read probe returned no evidence")
            except ReadsBlocked:
                raise
            except Exception:
                if previous is None:
                    raise
                self._retry_at = time.monotonic() + BACKOFF_SECONDS
                raise ReadsBlocked(BACKOFF_SECONDS) from None
            if self._retry_at != previous:
                raise ReadsBlocked(self.remaining())
            self._checked = True
            self._retry_at = None
            if previous is not None:
                logger.info("%s read probe succeeded. Resuming reads for this source.", self.source)
