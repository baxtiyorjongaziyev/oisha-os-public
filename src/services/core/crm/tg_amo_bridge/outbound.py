"""amoCRM chat -> Telegram (webhook payload dispatch through the manager's userbot)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from . import accounts
from . import media as media_mod
from .amojo_client import AmoJoClient, STATUS_DELIVERED, STATUS_ERROR
from .store import MessageStore

logger = logging.getLogger("TgAmoBridge.outbound")

_MAX_TEXT = 4096
_MAX_CAPTION = 1024
_MIN_INTERVAL = 1.0  # seconds between sends per account (ban safety)
_DIALOG_SCAN = 300  # recent dialogs fetched to refill the entity cache
_locks: Dict[str, asyncio.Lock] = {}
_bg_tasks: set = set()


async def _archive_then_cleanup(path: str, peer_id: int) -> None:
    try:
        await media_mod.archive_outbound(path, peer_id)
    finally:
        media_mod.cleanup(path)


def _log_outbound_shape(data: dict, media: Optional[dict]) -> None:
    """Log non-PII structural keys of amoJo media/empty webhooks for live verification."""
    msg = data.get("message")
    msg_dict = msg if isinstance(msg, dict) else {}
    nested = msg_dict.get("message")
    nested_dict = nested if isinstance(nested, dict) else {}
    inner = nested_dict or msg_dict
    media_field = "media" if inner.get("media") else ("media_url" if inner.get("media_url") else "none")
    raw_url = inner.get("media") or inner.get("media_url") or ""
    host = urlparse(raw_url).netloc if isinstance(raw_url, str) and raw_url.startswith("http") else ""
    logger.info(
        "[TG-AMO] outbound shape outer_keys=%s inner_keys=%s type=%s media_field=%s host=%s parsed=%s",
        sorted(msg_dict.keys()),
        sorted(nested_dict.keys()),
        str(inner.get("type") or ""),
        media_field,
        host,
        bool(media),
    )


def _extract(data: dict) -> Tuple[str, str, str, str]:
    """(amo_msg_id, text, client_id, source_external_id) from a webhook body.

    amoJo's exact shape is not verified against a live account, so both the
    flat form (message.text) and the nested form (message.message.text) are read.
    """
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    inner = message.get("message") if isinstance(message.get("message"), dict) else {}
    text = message.get("text") or inner.get("text") or ""
    amo_msg_id = str(message.get("msg_id") or inner.get("id") or message.get("id") or "")
    receiver = message.get("receiver") if isinstance(message.get("receiver"), dict) else {}
    conversation = message.get("conversation") if isinstance(message.get("conversation"), dict) else {}
    client_id = str(conversation.get("client_id") or receiver.get("id") or "")
    src = message.get("source") or data.get("source") or {}
    source = src.get("external_id") if isinstance(src, dict) else ""
    return amo_msg_id, text, client_id, source or ""


async def _ensure_peer(client: Any, store: MessageStore, tg_user_id: int) -> None:
    """Refill Telethon's entity cache for a bare user id.

    The userbot runs on a StringSession, so the cache is empty after every
    restart and send_message(int) raises ValueError until the client writes again.
    Whatever is still unresolved here surfaces as ValueError from the send itself.
    """
    try:
        await client.get_input_entity(tg_user_id)
        return
    except ValueError:
        logger.warning("[TG-AMO] peer not in entity cache, refreshing dialogs")
    await client.get_dialogs(limit=_DIALOG_SCAN)
    try:
        await client.get_input_entity(tg_user_id)
        return
    except ValueError:
        pass
    username = (await store.get_chat_link(tg_user_id) or {}).get("username")
    if not username:
        return
    try:
        # Caches the entity by id as a side effect; the send still goes by id,
        # so a username that changed hands cannot redirect the message.
        await client.get_input_entity(username)
    except Exception as exc:
        logger.warning("[TG-AMO] username resolve failed: %s", type(exc).__name__)


async def _send_and_record_parts(
    client: Any,
    store: MessageStore,
    account_key: str,
    amo_msg_id: str,
    tg_user_id: int,
    text: str,
    media: Optional[dict],
) -> Optional[str]:
    """Send message/file (recording each tg msg_id immediately for echo suppression)."""
    if media is None:
        sent = await client.send_message(tg_user_id, text)
        if amo_msg_id:
            await store.record(amo_msg_id, getattr(sent, "id", None), account_key, tg_user_id, "amo_out")
        return None
    file_rec = f"{amo_msg_id}:file" if amo_msg_id else ""
    caption, rest = (text[:_MAX_CAPTION] or None), text[_MAX_CAPTION:]
    path = None
    if not (file_rec and rest and await store.has_amo_msg(file_rec)):
        path = await media_mod.fetch_to_temp(media["url"], media["name"])
        try:
            sent = await client.send_file(
                tg_user_id,
                path,
                caption=caption,
                voice_note=media["type"] == "voice",
                force_document=media["type"] == "file",
            )
        except Exception:
            media_mod.cleanup(path)
            raise
        if amo_msg_id:
            rec_key = file_rec if rest else amo_msg_id
            await store.record(rec_key, getattr(sent, "id", None), account_key, tg_user_id, "amo_out")
    if rest:
        cont = await client.send_message(tg_user_id, rest)
        if amo_msg_id:
            await store.record(amo_msg_id, getattr(cont, "id", None), account_key, tg_user_id, "amo_out")
    return path


async def dispatch(
    data: dict, amojo: AmoJoClient, store: MessageStore
) -> Tuple[int, Dict[str, Any]]:
    """Send a manager reply from amoCRM to Telegram. Returns (http_status, body)."""
    amo_msg_id, text, client_id, source = _extract(data)
    media = media_mod.extract_outbound_media(data)
    if media is not None or not text:
        _log_outbound_shape(data, media)
    if not client_id:
        return 200, {"status": "ok", "warning": "no_recipient"}
    if (not text and media is None) or len(text) > _MAX_TEXT:
        return 400, {"error": "invalid_text"}
    from src.services.core.crm.wa_amo_bridge import bridge as wa_bridge, cloud_api as wa_api

    wa_id = wa_api.wa_id_from_conversation(client_id)
    if wa_id:
        return await wa_bridge.dispatch(
            amo_msg_id=amo_msg_id, text=text, media=media, wa_id=wa_id, amojo=amojo, store=store
        )
    try:
        tg_user_id = int(client_id)
        if tg_user_id <= 0:
            raise ValueError
    except ValueError:
        return 400, {"error": "invalid_recipient"}
    if amo_msg_id and await store.has_amo_msg(amo_msg_id):
        return 200, {"status": "ok", "duplicate": True}

    account = accounts.by_source(source)
    client = account.get_client()
    if client is None:
        return 503, {"error": "account_unavailable"}

    lock = _locks.setdefault(account.key, asyncio.Lock())
    path = None
    async with lock:
        try:
            await _ensure_peer(client, store, tg_user_id)
            path = await _send_and_record_parts(
                client, store, account.key, amo_msg_id, tg_user_id, text, media
            )
            await asyncio.sleep(_MIN_INTERVAL)
        except Exception as exc:
            media_mod.cleanup(path)
            logger.error("[TG-AMO] send failed: %s", type(exc).__name__)
            if amo_msg_id:
                await amojo.send_status(amo_msg_id, STATUS_ERROR, type(exc).__name__)
            return 502, {"error": "dispatch_failed"}

    if path:
        task = asyncio.create_task(_archive_then_cleanup(path, tg_user_id))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)

    if amo_msg_id:
        await amojo.send_status(amo_msg_id, STATUS_DELIVERED)
    return 200, {"status": "ok", "msg_id": amo_msg_id}
