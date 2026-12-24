"""Telegram Business qoralamalari: saqlash, atomar tasdiqlash, tugma ulash."""
from __future__ import annotations

import asyncio
import logging
import secrets
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Dict, Optional

from src.services.core.business_reply import context as ctx_mod
from src.services.core.business_reply import llm

logger = logging.getLogger(__name__)

_MAX_PENDING_DRAFTS = 100
_PENDING_DRAFTS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_DRAFT_LOCK = asyncio.Lock()


def draft_card(ctx: ctx_mod.ClientContext, client_text: str, draft: Optional[llm.Draft], note: str) -> str:
    """Egaga bot orqali yuboriladigan qoralama kartochkasi."""
    who = ctx.name or "Mijoz"
    if ctx.username:
        who += f" (@{ctx.username})"
    if ctx.phone:
        who += f" · +{ctx.phone}"
    sources = ", ".join(ctx.sources) or "yoʻq"
    lines = [f"💬 {who}", f"Kontekst: {sources}", "", f"Mijoz: {client_text[:600]}"]
    if draft and draft.text:
        lines.extend(["", f"Taklif ({draft.provider}):", draft.text])
    if note:
        lines.extend(["", f"Holat: {note}"])
    return "\n".join(lines)[:4000]


async def _ensure_drafts_table(conn: Any) -> None:
    from src.services.api_server.helpers import _maybe_await

    await _maybe_await(
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mrjon_pending_drafts ("
            "draft_id TEXT PRIMARY KEY, connection_id TEXT NOT NULL, chat_id INTEGER NOT NULL, "
            "message_id INTEGER DEFAULT 0, expected_text TEXT DEFAULT '', "
            "text TEXT NOT NULL, owner_id INTEGER NOT NULL, "
            "created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
    )


async def _db_save_draft(draft_id: str, entry: Dict[str, Any]) -> None:
    from src.services.api_server.helpers import _get_db_instance, _maybe_await

    try:
        db = await asyncio.wait_for(_maybe_await(_get_db_instance()), 4)
        if db is None or not hasattr(db, "get_connection"):
            return
        conn = await _maybe_await(db.get_connection())
        await _ensure_drafts_table(conn)
        await _maybe_await(
            conn.execute(
                "INSERT OR REPLACE INTO mrjon_pending_drafts "
                "(draft_id, connection_id, chat_id, message_id, expected_text, text, owner_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    draft_id, entry["connection_id"], entry["chat_id"], entry["message_id"],
                    entry["expected_text"], entry["text"], entry["owner_id"],
                ),
            )
        )
        await _maybe_await(conn.commit())
    except Exception:
        logger.debug("[BIZ-DRAFT] qoralama bazaga yozilmadi", exc_info=True)


async def _db_take_draft(draft_id: str) -> Optional[Dict[str, Any]]:
    from src.services.api_server.helpers import _get_db_instance, _maybe_await

    try:
        db = await asyncio.wait_for(_maybe_await(_get_db_instance()), 4)
        if db is None or not hasattr(db, "get_connection"):
            return None
        conn = await _maybe_await(db.get_connection())
        await _ensure_drafts_table(conn)
        cur = await _maybe_await(
            conn.execute(
                "SELECT connection_id, chat_id, message_id, expected_text, text, owner_id "
                "FROM mrjon_pending_drafts WHERE draft_id = ? LIMIT 1",
                (draft_id,),
            )
        )
        row = await _maybe_await(cur.fetchone())
        if not row:
            return None
        if isinstance(row, dict):
            return {
                "connection_id": str(row["connection_id"]), "chat_id": int(row["chat_id"]),
                "message_id": int(row.get("message_id") or 0), "expected_text": str(row.get("expected_text") or ""),
                "text": str(row["text"]), "owner_id": int(row["owner_id"]),
            }
        return {
            "connection_id": str(row[0]), "chat_id": int(row[1]),
            "message_id": int(row[2] or 0), "expected_text": str(row[3] or ""),
            "text": str(row[4]), "owner_id": int(row[5]),
        }
    except Exception:
        logger.debug("[BIZ-DRAFT] qoralama bazadan oʻqilmadi", exc_info=True)
        return None


async def _db_delete_draft(draft_id: str) -> None:
    from src.services.api_server.helpers import _get_db_instance, _maybe_await

    try:
        db = await asyncio.wait_for(_maybe_await(_get_db_instance()), 4)
        if db is None or not hasattr(db, "get_connection"):
            return
        conn = await _maybe_await(db.get_connection())
        await _ensure_drafts_table(conn)
        await _maybe_await(conn.execute("DELETE FROM mrjon_pending_drafts WHERE draft_id = ?", (draft_id,)))
        await _maybe_await(conn.commit())
    except Exception:
        logger.debug("[BIZ-DRAFT] qoralama bazadan oʻchirilmadi", exc_info=True)


async def store_pending_draft(
    connection_id: str, chat_id: int, message_id: int, text: str, owner_id: int, expected_text: str = ""
) -> str:
    draft_id = secrets.token_hex(6)
    entry = {
        "connection_id": connection_id,
        "chat_id": int(chat_id),
        "message_id": int(message_id or 0),
        "expected_text": expected_text[:1000],
        "text": text,
        "owner_id": int(owner_id or 0),
    }
    async with _DRAFT_LOCK:
        _PENDING_DRAFTS[draft_id] = entry
        while len(_PENDING_DRAFTS) > _MAX_PENDING_DRAFTS:
            _PENDING_DRAFTS.popitem(last=False)
    await _db_save_draft(draft_id, entry)
    return draft_id


async def claim_pending_draft(draft_id: str, actor_id: int) -> tuple[Optional[Dict[str, Any]], str]:
    """Egasi tekshiruvidan keyin qoralamani atomar band qilish (dubl yuborishni toʻsish)."""
    async with _DRAFT_LOCK:
        entry = _PENDING_DRAFTS.get(draft_id)
        if entry is None:
            entry = await _db_take_draft(draft_id)
        if not entry:
            return None, "Qoralama eskirgan yoki topilmadi."
        if entry.get("owner_id") and int(actor_id or 0) != int(entry["owner_id"]):
            return None, "Faqat egasi tasdiqlashi mumkin."
        _PENDING_DRAFTS.pop(draft_id, None)
    await _db_delete_draft(draft_id)
    return entry, ""


async def restore_pending_draft(draft_id: str, entry: Dict[str, Any]) -> None:
    """Faqat yuborish aniq yiqilganda qoralamani qayta tiklash."""
    async with _DRAFT_LOCK:
        _PENDING_DRAFTS[draft_id] = entry
        while len(_PENDING_DRAFTS) > _MAX_PENDING_DRAFTS:
            _PENDING_DRAFTS.popitem(last=False)
    await _db_save_draft(draft_id, entry)


def register_callbacks(
    dispatcher: Any,
    execute_fn: Callable[[str, str, int], Awaitable[Dict[str, Any]]],
) -> None:
    """Aiogram dispatcher uchun `bizdraft:send:<id>` va `bizdraft:drop:<id>` callback ulagichi."""
    if not hasattr(dispatcher, "callback_query"):
        return
    from aiogram import F

    @dispatcher.callback_query(F.data.startswith("bizdraft:"))
    async def _on_bizdraft(query: Any) -> None:
        parts = str(query.data or "").split(":", 2)
        if len(parts) != 3:
            await query.answer("Notoʻgʻri tugma", show_alert=False)
            return
        _, action, draft_id = parts
        try:
            actor_id = int(getattr(getattr(query, "from_user", None), "id", 0) or 0)
        except (TypeError, ValueError):
            actor_id = 0
        res = await execute_fn(action, draft_id, actor_id)
        await query.answer(res.get("message", ""), show_alert=not res.get("ok", False))
        if res.get("ok") and getattr(query, "message", None):
            try:
                suffix = "\n\n✅ Mijozga yuborildi." if action == "send" else "\n\n❌ Bekor qilindi."
                orig = getattr(query.message, "text", "") or ""
                await query.message.edit_text((orig + suffix)[:4000], reply_markup=None)
            except Exception:
                logger.debug("[BIZ-DRAFT] qoralama xabarini tahrirlab boʻlmadi", exc_info=True)
