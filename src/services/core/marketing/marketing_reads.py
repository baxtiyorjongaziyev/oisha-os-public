"""Read-only, paced amoCRM transport for the scheduled marketing job."""
from __future__ import annotations

import asyncio
import logging
import math
import time
from email.utils import parsedate_to_datetime

import requests

from src.services.utils.scan_shutdown import scan_checkpoint
from . import attribution_store

log = logging.getLogger(__name__)
_CHUNK = 40
_GAP = 0.5


class ReadPaused(Exception):
    """Do not start another stage or replay a delivery after a blocked read."""


def retry_seconds(value, attempt):
    delay = 30 * (2 ** (attempt - 1))
    if not isinstance(value, str):
        return delay
    try:
        if value.isdecimal():
            return max(delay, int(value)) if len(value) <= 10 else delay
        return max(delay, math.ceil(parsedate_to_datetime(value).timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return delay


def _cooldown(until=None):
    with attribution_store._connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS marketing_read_pause (id INTEGER PRIMARY KEY, until_ts REAL)")
        if until is not None:
            db.execute(
                "INSERT INTO marketing_read_pause VALUES(1, ?) "
                "ON CONFLICT(id) DO UPDATE SET until_ts=max(until_ts, excluded.until_ts)", (until,),
            )
        row = db.execute("SELECT until_ts FROM marketing_read_pause WHERE id=1").fetchone()
        return float(row[0]) if row else 0


class MarketingReads:
    """One sequential reader covers leads, events, users and consent checks."""

    def __init__(self, client):
        self.client = client
        self.base_url = client.base_url
        self._remaining = []
        self._leads = {}
        self._next = 0.0
        self._started = False
        self._refreshed = False
        self.requests = 0
        self.limits = 0

    def prepare(self, rows):
        self._remaining = list(dict.fromkeys(int(r["lead_id"]) for r in rows))
        self._leads.clear()

    async def _wait(self, delay):
        end = time.monotonic() + delay
        while (remaining := end - time.monotonic()) > 0:
            scan_checkpoint()
            await asyncio.sleep(min(remaining, 1))

    async def _send(self, fn, url, kwargs):
        await self._wait(max(0, self._next - time.monotonic()))
        scan_checkpoint()
        self.requests += 1
        self._next = time.monotonic() + _GAP
        return await self.client._request_with_auth(fn, url, **kwargs)

    async def _refresh(self):
        refresh = getattr(self.client, "refresh_token", None)
        if self._refreshed or not callable(refresh):
            raise ReadPaused("HTTP 401")
        self._refreshed = True
        scan_checkpoint()
        try:
            renewed = await asyncio.to_thread(refresh)
        except Exception as exc:
            raise ReadPaused("OAuth refresh failed") from exc
        if not renewed:
            raise ReadPaused("HTTP 401")

    async def _request_with_auth(self, fn, url, **kwargs):
        if fn is not requests.get or not url.startswith(self.base_url + "/api/v4/"):
            raise ValueError("Marketing reads require a CRM GET")
        if not self._started:
            if await asyncio.to_thread(_cooldown) > time.time():
                raise ReadPaused("Previous 429 cooldown")
            self._started = True
        for attempt in (1, 2, 3):
            response = await self._send(fn, url, kwargs)
            if response.status_code == 401:
                await self._refresh()
                response = await self._send(fn, url, kwargs)
            if response.status_code in (401, 403):
                raise ReadPaused(f"HTTP {response.status_code}")
            if response.status_code != 429:
                return response
            self.limits += 1
            wait = retry_seconds(response.headers.get("Retry-After"), attempt)
            until = await asyncio.to_thread(_cooldown, time.time() + wait)
            log.warning("[ADS ATTRIBUTION] HTTP 429, waiting %ds before next read", wait)
            if attempt == 3 or self.limits >= 4 or wait > 300:
                raise ReadPaused("HTTP 429")
            await self._wait(max(wait, until - time.time()))
        raise ReadPaused("HTTP 429")

    async def _get(self, path, params=None):
        response = await self._request_with_auth(
            requests.get, f"{self.base_url}/api/v4/{path}", params=params, timeout=25,
        )
        if response.status_code == 204 and path == "leads":
            return {"_embedded": {"leads": []}}
        if response.status_code in (204, 404):
            return {}
        if response.status_code != 200:
            raise ReadPaused(f"HTTP {response.status_code}")
        return response.json()

    async def seller_name(self, uid):
        user = await self._get(f"users/{int(uid)}")
        return (user.get("name") or "") if user.get("id") == uid else ""

    async def _load_chunk(self):
        ids = self._remaining[:_CHUNK]
        params = [("limit", _CHUNK)] + [("filter[id][]", key) for key in ids]
        try:
            payload = await self._get("leads", params)
            items = payload.get("_embedded", {}).get("leads")
            if not isinstance(items, list):
                raise ReadPaused("Empty or invalid batch")
            leads = {lead["id"]: lead for lead in items}
        except (AttributeError, KeyError, ValueError, TypeError, requests.RequestException) as exc:
            raise ReadPaused("Batch unavailable") from exc
        if len(items) != len(leads) or set(leads).difference(ids):
            raise ReadPaused("Unexpected lead IDs")
        self._leads.update({key: leads.get(key) if items else {} for key in ids})
        del self._remaining[:len(ids)]

    async def get_lead(self, key):
        if key not in self._leads and self._remaining:
            await self._load_chunk()
        lead = self._leads.get(key)
        if lead is None:
            lead = await self._get(f"leads/{int(key)}")
        if not lead or lead.get("id") != key or type(lead.get("status_id")) is not int:
            return None
        return lead
