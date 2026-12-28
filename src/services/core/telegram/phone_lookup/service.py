"""Seller phone -> Telegram user lookup with cache, daily quota and a scout account.

A dedicated "scout" Telegram account (``SCOUT_SESSION_STRING``) absorbs the
contact-import limit so the production userbot is never put at risk. Without a
scout session the production lookup is used under a much lower daily cap.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from src.services.core.telegram.phone_lookup import sources, store

logger = logging.getLogger("OishaPhoneLookup")

SCOUT_DAILY_LIMIT_DEFAULT = 150
PROD_DAILY_LIMIT_DEFAULT = 20

STATUS_FOUND = "found"
STATUS_NOT_FOUND = "not_found"
STATUS_LIMIT = "limit"
STATUS_INVALID = "invalid"
STATUS_ERROR = "error"

Lookup = Callable[[str], Awaitable[dict[str, Any] | None]]


@dataclass
class LookupResult:
    status: str
    phone: str = ""
    user: dict[str, Any] | None = None
    cached: bool = False
    # Usernames seen next to the number in messages: probable, not confirmed.
    candidates: list[str] = field(default_factory=list)


def normalize_phone(raw: str) -> str:
    """Return ``+998XXXXXXXXX`` style E.164, or "" when it is not a phone."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 9:
        digits = "998" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if not 10 <= len(digits) <= 15:
        return ""
    return "+" + digits


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _user_dict(user: Any) -> dict[str, Any]:
    return {
        "user_id": int(getattr(user, "id", 0) or 0),
        "username": getattr(user, "username", None),
        "first_name": getattr(user, "first_name", None) or "",
        "last_name": getattr(user, "last_name", None) or "",
    }


class ScoutClient:
    """Lazy Telethon client for the dedicated lookup account."""

    def __init__(self, session_string: str):
        self._session_string = session_string
        self._client: Any = None
        self._lock = asyncio.Lock()

    async def _get(self) -> Any:
        async with self._lock:
            if self._client is None:
                from telethon import TelegramClient
                from telethon.sessions import StringSession

                from src.settings import settings

                self._client = TelegramClient(
                    StringSession(self._session_string), settings.API_ID, settings.API_HASH
                )
            if not self._client.is_connected():
                await self._client.connect()
            return self._client

    async def lookup(self, phone: str) -> dict[str, Any] | None:
        from telethon.errors import PhoneNotOccupiedError
        from telethon.tl.functions.contacts import ResolvePhoneRequest

        from src.services.core.telegram.temp_contacts import (
            delete_temp_contact,
            import_temp_contact,
            is_flood_error,
        )

        client = await self._get()
        try:
            result = await client(ResolvePhoneRequest(phone=phone))
            if getattr(result, "users", None):
                return _user_dict(result.users[0])
            return None
        except PhoneNotOccupiedError:
            return None
        except Exception as exc:
            if is_flood_error(exc):
                raise
            logger.info("[PHONE-LOOKUP] resolvePhone failed (%s), import fallback", type(exc).__name__)
        user, newly_imported = await import_temp_contact(client, phone)
        try:
            return _user_dict(user) if user is not None else None
        finally:
            if newly_imported and user is not None:
                await delete_temp_contact(client, getattr(user, "id", None))


class PhoneLookupService:
    def __init__(
        self,
        db_pool: Any,
        *,
        prod_lookup: Lookup | None = None,
        scout_lookup: Lookup | None = None,
        daily_limit: int | None = None,
        get_search_client: Callable[[], Any] | None = None,
    ):
        self.db_pool = db_pool
        self._get_search_client = get_search_client
        if scout_lookup is None:
            session = os.getenv("SCOUT_SESSION_STRING", "").strip()
            if session:
                scout_lookup = ScoutClient(session).lookup
        self._lookup = scout_lookup or prod_lookup
        self.uses_scout = scout_lookup is not None
        if daily_limit is None:
            daily_limit = (
                _int_env("SCOUT_LOOKUP_DAILY_LIMIT", SCOUT_DAILY_LIMIT_DEFAULT)
                if self.uses_scout
                else _int_env("PROD_LOOKUP_DAILY_LIMIT", PROD_DAILY_LIMIT_DEFAULT)
            )
        self.daily_limit = daily_limit

    @property
    def available(self) -> bool:
        return self._lookup is not None

    async def lookup(self, raw_phone: str, *, use_quota: bool = True) -> LookupResult:
        """Resolve a phone: own links, then Telegram, then usernames seen beside it."""
        phone = normalize_phone(raw_phone)
        if not phone:
            return LookupResult(STATUS_INVALID)
        linked = await sources.find_linked_user(self.db_pool, phone)
        if linked and linked["username"]:
            return LookupResult(STATUS_FOUND, phone, linked, cached=True)
        result = await self._resolve(phone, use_quota=use_quota)
        if linked and result.status != STATUS_FOUND:
            result = LookupResult(STATUS_FOUND, phone, linked, cached=True)
        if not (result.user or {}).get("username"):
            result.candidates = await sources.find_candidates(
                self.db_pool, phone, get_client=self._get_search_client
            )
        return result

    async def _resolve(self, phone: str, *, use_quota: bool) -> LookupResult:
        cached = await store.get_cached(self.db_pool, phone)
        if cached is not None:
            status = STATUS_FOUND if cached["found"] else STATUS_NOT_FOUND
            return LookupResult(status, phone, cached["user"], cached=True)
        if self._lookup is None:
            return LookupResult(STATUS_ERROR, phone)
        if use_quota and not await store.try_take_quota(self.db_pool, self.daily_limit):
            return LookupResult(STATUS_LIMIT, phone)
        try:
            user = await self._lookup(phone)
        except Exception as exc:  # noqa: BLE001 - lookup must never crash the handler
            logger.warning("[PHONE-LOOKUP] lookup failed for %s: %s", phone[-4:], type(exc).__name__)
            return LookupResult(STATUS_ERROR, phone)
        await store.put_cached(self.db_pool, phone, user)
        return LookupResult(STATUS_FOUND if user else STATUS_NOT_FOUND, phone, user)

    async def lookup_card(self, raw_phone: str) -> dict[str, Any]:
        """Admin private chat: the same lookup as a plain dict, without the seller quota."""
        result = await self.lookup(raw_phone, use_quota=False)
        return {**(result.user or {}), "status": result.status, "candidates": result.candidates}
