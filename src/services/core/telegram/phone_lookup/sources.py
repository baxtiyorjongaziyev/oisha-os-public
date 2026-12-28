"""Usernames that appear next to a phone number in data Oisha can already read.

Sources: Oisha's own client tables (exact link), stored conversations, chats of
the connected account and Telegram's free public post search. The last three only
prove that a number and a username stood in one message, so they are returned as
candidates, never as a confirmed owner of the number.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

logger = logging.getLogger("OishaPhoneLookup")

MAX_CANDIDATES = 3
# A handle written next to this many different numbers is a signature, not a person.
SHARED_HANDLE_PHONES = 3
SEARCH_TIMEOUT_SEC = 20
_ROW_LIMIT = 300
_TELEGRAM_LIMIT = 20

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?998[\s\-()]*)?\d{2}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
# "t.me/channel/123" is a link to a post, "name@mail" is an e-mail.
_HANDLE_RE = re.compile(r"(?:(?<![\w.])@|\bt\.me/)([A-Za-z][A-Za-z0-9_]{4,31})(?![\w/])")
_RESERVED = {"joinchat", "addstickers", "share", "proxy", "socks", "boost", "addlist"}

_LINK_QUERIES = (
    "SELECT phone, user_id, username, first_name, last_name FROM users WHERE phone LIKE ? LIMIT 20",
    "SELECT phone, tg_user_id AS user_id, username FROM tg_amo_chat_links WHERE phone LIKE ? LIMIT 20",
)


def phone_tail(phone: str) -> str:
    return _full_digits(phone)[-9:]


def _full_digits(phone: str) -> str:
    """All digits with the country code; a bare 9-digit number is Uzbek."""
    digits = re.sub(r"\D", "", phone or "")
    return "998" + digits if len(digits) == 9 else digits


def _phones_in(text: str) -> set[str]:
    return {_full_digits(m) for m in _PHONE_RE.findall(text or "")}


def _handles_in(text: str) -> set[str]:
    found = {h.lower() for h in _HANDLE_RE.findall(text or "")}
    return {h for h in found if h not in _RESERVED and not h.endswith("bot")}


def count_pairs(texts: Iterable[str], phone: str) -> Counter[str]:
    """Count handles in texts that hold exactly this one number and one handle."""
    wanted, pairs = {_full_digits(phone)}, Counter()
    for text in texts:
        handles = _handles_in(text)
        if len(handles) == 1 and _phones_in(text) == wanted:
            pairs.update(handles)
    return pairs


async def find_linked_user(db_pool: Any, phone: str) -> dict[str, Any] | None:
    """Return the client Oisha has already tied to this number, username first."""
    best: dict[str, Any] | None = None
    for query in _LINK_QUERIES:
        try:
            rows = await db_pool.execute(query, [f"%{phone_tail(phone)}"])
        except Exception as exc:  # noqa: BLE001 - a missing table must not stop the lookup
            logger.debug("[PHONE-LOOKUP] link source skipped: %s", type(exc).__name__)
            continue
        for raw in rows or []:
            row = dict(raw)
            # The query matches the last nine digits; another country can share them.
            if _full_digits(str(row.get("phone") or "")) != _full_digits(phone):
                continue
            user = {
                "user_id": int(row.get("user_id") or 0),
                "username": (row.get("username") or "").lstrip("@") or None,
                "first_name": row.get("first_name") or "",
                "last_name": row.get("last_name") or "",
            }
            if user["username"]:
                return user
            if user["user_id"] > 0 and best is None:
                best = user
    return best


async def _stored_texts(db_pool: Any, pattern: str) -> list[str]:
    rows = await db_pool.execute(
        "SELECT message_text FROM message_logs WHERE message_text LIKE ? ORDER BY id DESC LIMIT ?",
        [pattern, _ROW_LIMIT],
    )
    return [str(dict(r).get("message_text") or "") for r in rows or []]


async def _from_stored_messages(db_pool: Any, phone: str) -> Counter[str]:
    t = phone_tail(phone)
    return count_pairs(await _stored_texts(db_pool, f"%{t[:2]}%{t[2:5]}%{t[5:7]}%{t[7:]}%"), phone)


async def _from_telegram(client: Any, phone: str) -> Counter[str]:
    """Search the account's chats, then public posts (free quota only, never paid)."""
    from telethon.tl.functions.channels import SearchPostsRequest
    from telethon.tl.types import InputPeerEmpty

    async def _chats() -> list[str]:
        found = client.iter_messages(None, search=phone_tail(phone), limit=_TELEGRAM_LIMIT)
        return [m.message or "" async for m in found]

    async def _public_posts() -> list[str]:
        result = await client(
            SearchPostsRequest(
                offset_rate=0, offset_peer=InputPeerEmpty(), offset_id=0,
                limit=_TELEGRAM_LIMIT, query=phone,
            )
        )
        return [getattr(m, "message", "") or "" for m in getattr(result, "messages", None) or []]

    texts: list[str] = []
    for source in (_chats, _public_posts):
        try:
            texts += await asyncio.wait_for(source(), SEARCH_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - one closed source must not hide the other
            logger.info("[PHONE-LOOKUP] %s skipped: %s", source.__name__, type(exc).__name__)
    return count_pairs(texts, phone)


def _is_staff(handle: str) -> bool:
    from src.services.core.crm.team_roster import find_staff

    try:
        return find_staff(handle) is not None
    except Exception:  # noqa: BLE001 - an unreadable roster must not stop the lookup
        logger.debug("[PHONE-LOOKUP] roster check skipped", exc_info=True)
        return False


async def _is_shared(db_pool: Any, handle: str) -> bool:
    phones: set[str] = set()
    for text in await _stored_texts(db_pool, f"%{handle}%"):
        if handle in _handles_in(text):
            phones |= _phones_in(text)
    return len(phones) >= SHARED_HANDLE_PHONES


async def _personal_handles(db_pool: Any, pairs: Counter[str]) -> list[str]:
    """Drop staff and signature handles, keep the most frequent of the rest."""
    result: list[str] = []
    for handle, _count in pairs.most_common(MAX_CANDIDATES * 3):
        try:
            shared = await _is_shared(db_pool, handle)
        except Exception:  # noqa: BLE001
            shared = False
        if not shared and not _is_staff(handle):
            result.append(handle)
        if len(result) == MAX_CANDIDATES:
            break
    return result


async def find_candidates(
    db_pool: Any, phone: str, *, get_client: Callable[[], Any] | None = None
) -> list[str]:
    """Return up to ``MAX_CANDIDATES`` probable usernames, most frequent first.

    Only Uzbek numbers: the message pattern does not recognise other formats.
    """
    if not re.fullmatch(r"998\d{9}", _full_digits(phone)):
        return []
    try:
        stored = await _personal_handles(db_pool, await _from_stored_messages(db_pool, phone))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[PHONE-LOOKUP] stored messages skipped: %s", type(exc).__name__)
        stored = []
    client = get_client() if get_client else None
    if stored or client is None:
        return stored
    return await _personal_handles(db_pool, await _from_telegram(client, phone))
