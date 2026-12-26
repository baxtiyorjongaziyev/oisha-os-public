"""A seller's reply from the deal card, sent at most once.

A row is written before the attempt and one request id is attempted once, ever. If Telegram did
not say "sent" or "refused", the result is unknown and nobody retries it: a second message to a
client is worse than a missing one. The text itself is not stored, only its digest.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time

from src.api.rbac import Permission, Role, has_permission

from ...business_reply import human_turn
from ..tg_amo_bridge import accounts, outbound
from . import chats

logger = logging.getLogger(__name__)
SCHEMA = """CREATE TABLE IF NOT EXISTS parallel_crm_chat_replies (
    id TEXT PRIMARY KEY, lead_id INTEGER NOT NULL, chat_id TEXT NOT NULL, actor TEXT NOT NULL,
    digest TEXT NOT NULL, state TEXT NOT NULL, created_at INTEGER NOT NULL, changed_at INTEGER NOT NULL)"""
MAX_TEXT = 4096
_SEND_TIMEOUT = 25
_STUCK = 90  # a row still "sending" after this long lost its process: the result is unknown
_REPEAT = 10 * 60
MESSAGES = {
    "sending": "Yuborilmoqda…",
    "sent": "Yuborildi.",
    "failed": "Yuborilmadi: Telegram xabarni qabul qilmadi. Mijozga hech narsa bormadi.",
    "unknown": "Yuborilgani nomaʼlum. Qayta yubormang, avval Telegramda tekshiring.",
}
OFF = "Kartadan javob yozish hali yoqilmagan. Hozircha amoCRMʼda javob bering."
NOT_HERE = "Bu kanalga kartadan javob yozib boʻlmaydi. amoCRMʼda javob bering."


class Refused(RuntimeError):
    """Nothing was sent; the text is shown to the seller."""


def allowed(principal) -> bool:
    """``OISHA_CRM_CHAT_REPLY``: off by default, ``owner`` for the owner's own trial, ``1`` for everybody."""
    mode = os.getenv("OISHA_CRM_CHAT_REPLY", "0").strip().lower()
    if not has_permission(principal, Permission.LEAD_WRITE):
        return False
    return mode == "1" or (mode == "owner" and principal.role is Role.OWNER)


def why_not(principal, dialog, problem="") -> str:
    if not dialog.own:
        return NOT_HERE
    if not allowed(principal):
        return OFF
    return "Yozishma oʻqilmaguncha javob yozib boʻlmaydi." if problem else ""


def public(row, now=None) -> dict:
    state = row["state"]
    if state == "sending" and (now or time.time()) - row["created_at"] > _STUCK:
        state = "unknown"
    return {"state": state, "message": MESSAGES[state]}


async def find(store, request_id):
    rows = await store.sql("SELECT * FROM parallel_crm_chat_replies WHERE id=?", (request_id,))
    return dict(rows[0]) if rows else None


async def _claim(store, request_id, lead_id, chat, actor, digest) -> bool:
    now = int(time.time())
    rows = await store.sql(
        """INSERT INTO parallel_crm_chat_replies (id,lead_id,chat_id,actor,digest,state,created_at,changed_at)
           SELECT ?,?,?,?,?,'sending',?,? WHERE NOT EXISTS (
             SELECT 1 FROM parallel_crm_chat_replies
             WHERE chat_id=? AND digest=? AND state<>'failed' AND created_at>?)
           ON CONFLICT(id) DO NOTHING RETURNING id""",
        (request_id, lead_id, chat, actor, digest, now, now, chat, digest, now - _REPEAT))
    return bool(rows)


async def _finish(store, request_id, state) -> dict:
    await store.sql("UPDATE parallel_crm_chat_replies SET state=?, changed_at=? WHERE id=?",
                    (state, int(time.time()), request_id))
    return {"state": state, "message": MESSAGES[state]}


async def _attempt(client, peer, text) -> str:
    from telethon.errors import RPCError

    try:
        await asyncio.wait_for(client.send_message(peer, text, parse_mode=None), _SEND_TIMEOUT)
        return "sent"
    except (RPCError, ValueError) as exc:  # Telegram refused, or it never left this process
        logger.warning("[CRM-CHAT] refused: %s", type(exc).__name__)
        return "failed"
    except Exception as exc:
        logger.error("[CRM-CHAT] outcome unknown: %s", type(exc).__name__)
        return "unknown"


async def send(store, amojo, dialog, principal, request_id, text, seen, recheck) -> dict:
    """``recheck`` runs last before the send and raises when the seller lost this deal meanwhile."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    known = await find(store, request_id)
    if known:
        if (known["actor"], known["chat_id"], known["digest"]) != (principal.subject, dialog.chat, digest):
            raise Refused("Soʻrov raqami boshqa xabarga tegishli. Kartani qayta oching.")
        return public(known)
    if reason := why_not(principal, dialog):
        raise Refused(reason)
    client = accounts.OWNER.get_client()
    if client is None:
        raise Refused("Telegram hozir ulanmagan. Xabar yuborilmadi.")
    async with outbound._locks.setdefault(accounts.OWNER.key, asyncio.Lock()):
        try:
            peer, newest = await chats.peer(amojo, dialog)
        except (chats.ChatsUnavailable, AttributeError, KeyError, TypeError, ValueError) as exc:
            raise Refused("Suhbatni tekshirib boʻlmadi. Xabar yuborilmadi.") from exc
        if newest != seen:
            raise Refused("Suhbatda yangi xabar bor. Uni oʻqib, keyin yuboring.")
        async with human_turn.lock(peer):
            if not await _claim(store, request_id, dialog.lead, dialog.chat, principal.subject, digest):
                raced = await find(store, request_id)
                if raced:
                    return public(raced)
                raise Refused("Shu matn hozirgina yuborilgan. Qayta yuborilmadi.")
            try:
                await outbound._ensure_peer(client, _bridge_store(), peer)
                await recheck()
            except BaseException:
                await _finish(store, request_id, "failed")
                raise
            before = human_turn.hold(peer)
            state = await _attempt(client, peer, text)
            if state == "failed":
                human_turn.release(peer, before)
            result = await _finish(store, request_id, state)
        await asyncio.sleep(outbound._MIN_INTERVAL)
        return result


def _bridge_store():
    from ..tg_amo_bridge.store import MessageStore

    return MessageStore()
