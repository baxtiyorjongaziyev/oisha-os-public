"""WhatsApp webhook -> amoCRM chat, and amoCRM reply -> WhatsApp.

Uses the same amoJo custom channel as the Telegram bridge. WhatsApp chats are
told apart by a ``wa:<wa_id>`` conversation/client id, so outbound.dispatch can
route a manager reply to WhatsApp instead of a Telegram userbot.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Dict, Optional, Tuple

from . import cloud_api
from ..privacy_exclusions import is_private_contact
from ..tg_amo_bridge.amojo_client import STATUS_DELIVERED, STATUS_ERROR, AmoJoClient
from ..tg_amo_bridge.store import MessageStore

logger = logging.getLogger("WaAmoBridge")

ACCOUNT_KEY = "wa"

_locks: Dict[str, list] = {}  # key -> [lock, users]
_amojo: Optional[AmoJoClient] = None


@contextlib.asynccontextmanager
async def _locked(key: str):
    """Per-message lock so concurrent retries cannot both pass the dedupe check.
    The entry is dropped once no caller holds or waits on it, on every exit path."""
    entry = _locks.setdefault(key, [asyncio.Lock(), 0])
    entry[1] += 1
    try:
        async with entry[0]:
            yield
    finally:
        entry[1] -= 1
        if entry[1] == 0:
            _locks.pop(key, None)


async def get_amojo() -> Optional[AmoJoClient]:
    """amoJo client for WhatsApp, also when the Telegram bridge flag is off."""
    global _amojo
    from ..tg_amo_bridge import config, runtime

    client = runtime.get_amojo()
    if client is None:
        if _amojo is None:
            _amojo = config.build_amojo_client()
        client = _amojo
    if client is not None and not client.scope_id:
        try:
            await client.connect()
        except Exception as exc:
            logger.error("[WA-AMO] amoJo connect failed: %s", type(exc).__name__)
    return client

_PLACEHOLDERS = {
    "image": "[rasm]",
    "video": "[video]",
    "audio": "[ovozli xabar]",
    "voice": "[ovozli xabar]",
    "document": "[fayl]",
    "sticker": "[stiker]",
    "location": "[joylashuv]",
    "contacts": "[kontakt]",
}


def _describe(msg: dict) -> str:
    kind = msg.get("type", "")
    if kind == "text":
        return str((msg.get("text") or {}).get("body") or "").strip()
    if kind == "button":
        return str((msg.get("button") or {}).get("text") or "").strip()
    if kind == "interactive":
        inter = msg.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return str(reply.get("title") or "").strip()
    caption = str((msg.get(kind) or {}).get("caption") or "").strip() if isinstance(msg.get(kind), dict) else ""
    placeholder = _PLACEHOLDERS.get(kind, f"[{kind}]" if kind else "")
    return f"{placeholder} {caption}".strip()


def iter_messages(body: dict):
    """Yield (message, contact_name) pairs from a Meta whatsapp_business_account webhook."""
    if not isinstance(body, dict) or body.get("object") != "whatsapp_business_account":
        return
    own_pid = cloud_api.phone_number_id()
    if not own_pid:
        logger.warning("[WA-AMO] WHATSAPP_PHONE_NUMBER_ID unset; ignoring webhook")
        return
    for entry in body.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            value = (change or {}).get("value") or {}
            pid = str((value.get("metadata") or {}).get("phone_number_id") or "")
            if pid != own_pid:
                continue  # another number on the same app/WABA
            names = {
                str(c.get("wa_id")): str((c.get("profile") or {}).get("name") or "")
                for c in value.get("contacts") or []
                if isinstance(c, dict)
            }
            for msg in value.get("messages") or []:
                if isinstance(msg, dict) and msg.get("from") and msg.get("id"):
                    yield msg, names.get(str(msg["from"]), "")


async def handle_webhook(body: dict, amojo: AmoJoClient, store: MessageStore) -> Tuple[int, int]:
    """Forward incoming WhatsApp messages to amoCRM. Returns (sent, failed);
    failed > 0 means the caller should answer non-2xx so Meta retries."""
    sent = failed = 0
    for msg, name in iter_messages(body):
        if failed:
            break  # later messages wait for Meta's retry, so order is kept
        wa_id = "".join(ch for ch in str(msg["from"]) if ch.isdigit())
        rec_key = f"wa-in:{msg['id']}"
        text = _describe(msg)
        if not wa_id or not text:
            continue
        phone = f"+{wa_id}"
        if is_private_contact(phone=phone):
            continue
        async with _locked(f"wa-sender:{wa_id}"):  # keeps per-sender order
            if await store.has_amo_msg(rec_key):
                continue  # Meta retries webhooks
            event = amojo.build_message_event(
                conversation_id=cloud_api.conversation_id(wa_id),
                sender_id=cloud_api.conversation_id(wa_id),
                sender_name=name or phone,
                text=text,
                phone=phone,
            )
            if await amojo.send_event(event) is None:
                logger.warning("[WA-AMO] amoCRM rejected an inbound WhatsApp message")
                failed += 1
                break
            await store.record(rec_key, None, ACCOUNT_KEY, int(wa_id), "wa_in")
            sent += 1
    return sent, failed


async def dispatch(
    *,
    amo_msg_id: str,
    text: str,
    media: Optional[dict],
    wa_id: str,
    amojo: AmoJoClient,
    store: MessageStore,
) -> Tuple[int, Dict[str, Any]]:
    """Send an amoCRM manager reply to WhatsApp. Returns (http_status, body)."""
    if not cloud_api.enabled():
        return 503, {"error": "whatsapp_bridge_disabled"}
    if is_private_contact(phone=f"+{wa_id}"):
        if amo_msg_id:
            await amojo.send_status(amo_msg_id, STATUS_ERROR, "private_contact")
        return 403, {"error": "private_contact"}
    if not amo_msg_id:
        return 400, {"error": "missing_msg_id"}  # no stable idempotency key
    key = amo_msg_id
    media_key = f"{amo_msg_id}:media" if amo_msg_id else ""
    async with _locked(key):
        if amo_msg_id and await store.has_amo_msg(amo_msg_id):
            return 200, {"status": "ok", "duplicate": True}
        split = cloud_api.text_needs_separate_message(text, media)
        wamid, error = "", ""
        if media is not None and split and media_key and await store.has_amo_msg(media_key):
            wamid = "media-already-sent"  # earlier attempt delivered the attachment
        else:
            wamid, error = await cloud_api.send(wa_id, text, media)
            if wamid and split and media_key:
                await store.record(media_key, None, ACCOUNT_KEY, int(wa_id), "wa_out_part")
        if wamid and split:
            wamid, error = await cloud_api.send(wa_id, text, None)
        if not wamid:
            if amo_msg_id:
                await amojo.send_status(amo_msg_id, STATUS_ERROR, error)
            return 502, {"error": "dispatch_failed"}
        if amo_msg_id:
            await store.record(amo_msg_id, None, ACCOUNT_KEY, int(wa_id), "wa_out")
            await amojo.send_status(amo_msg_id, STATUS_DELIVERED)
    return 200, {"status": "ok", "msg_id": amo_msg_id}
