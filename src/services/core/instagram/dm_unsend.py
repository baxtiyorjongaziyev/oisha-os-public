"""Mijoz qaytarib olgan (unsend) Direct xabarini saqlangan suhbatlardan oʻchirish.

Meta `message.is_deleted` hodisasida faqat xabar identifikatorini (mid) yuboradi, matnni emas.
Shu sabab har kiruvchi xabar uchun mid va matn izi (sha256) saqlanadi, matnning oʻzi takror
yozilmaydi. amoCRMʼga allaqachon yozilgan izoh va Telegram guruhidagi xabarnoma oʻchirilmaydi.
"""
from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time
from collections import deque
from typing import Any, Optional

import structlog

from src.services.core.chat_manager import store

logger = structlog.get_logger("InstagramDMUnsend")

_DDL = """CREATE TABLE IF NOT EXISTS ig_dm_message_ids (
    mid TEXT PRIMARY KEY, sender TEXT NOT NULL, digest TEXT NOT NULL, created INTEGER NOT NULL)"""
# Oʻchirish hodisasi xabarning oʻzidan oldin ishlansa, xabar keyin yozilib qolmasin.
_unsent: deque = deque(maxlen=2000)


def digest(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode()).hexdigest()


def is_unsent(mid: str) -> bool:
    return bool(mid) and mid in _unsent


def iter_unsent(entry: dict) -> list[tuple[str, str]]:
    """(sender_id, mid): mijoz oʻchirgan xabarlar."""
    out: list[tuple[str, str]] = []
    for event in entry.get("messaging", []) or []:
        msg = event.get("message") or {}
        sender = str((event.get("sender") or {}).get("id") or "")
        if msg.get("is_deleted") and not msg.get("is_echo") and sender and msg.get("mid"):
            out.append((sender, str(msg["mid"])))
    return out


def _remember(mid: str, sender: str, text: str) -> None:
    with store._conn() as db:
        db.execute(_DDL)
        db.execute("INSERT OR REPLACE INTO ig_dm_message_ids VALUES (?,?,?,?)",
                   (mid, sender, digest(text), int(time.time())))


async def remember(mid: str, sender: str, text: str) -> None:
    if not mid:
        return
    try:
        await asyncio.to_thread(_remember, mid, sender, text)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("[IG-UNSEND] id not saved", error=type(exc).__name__)


def _lookup(mid: str, sender: str) -> str:
    with store._conn() as db:
        db.execute(_DDL)
        row = db.execute("SELECT digest FROM ig_dm_message_ids WHERE mid=? AND sender=?",
                         (mid, sender)).fetchone()
    return row["digest"] if row else ""


def _erase_chat(sender: str, wanted: str) -> int:
    """Chat Manager tarixi va shu xabardan olingan vaqtinchalik telefon. Oʻchirilganlar soni."""
    from .direct_sources import numbers

    with store._conn() as db:
        dialog = db.execute("SELECT id, last_text FROM dialogs WHERE channel='instagram' AND external_id=?",
                            (sender,)).fetchone()
        if not dialog:
            return 0
        rows = db.execute("SELECT id, text FROM dialog_messages WHERE dialog_id=? AND direction='in' "
                          "ORDER BY id DESC", (dialog["id"],)).fetchall()
        row = next((r for r in rows if digest(r["text"]) == wanted), None)
        if row is None:
            return 0
        db.execute("DELETE FROM dialog_messages WHERE id=?", (row["id"],))
        if dialog["last_text"] == row["text"][:300]:
            last = db.execute("SELECT text FROM dialog_messages WHERE dialog_id=? ORDER BY id DESC LIMIT 1",
                              (dialog["id"],)).fetchone()
            db.execute("UPDATE dialogs SET last_text=? WHERE id=?",
                       (last["text"][:300] if last else "", dialog["id"]))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='ig_direct_callbacks'").fetchone():
            for number in numbers(row["text"]):
                db.execute("DELETE FROM ig_direct_callbacks WHERE identity=? AND number=?",
                           (f"direct:ig:{sender}", number))
    return 1


def _forget(mid: str) -> None:
    with store._conn() as db:
        db.execute("DELETE FROM ig_dm_message_ids WHERE mid=?", (mid,))


async def erase(sender: str, mid: str, db: Optional[Any]) -> bool:
    """Saqlangan nusxalarni oʻchiradi. Mijoz navbati (sender lock) ichida chaqiriladi."""
    from . import dm_manager

    try:
        wanted = await asyncio.to_thread(_lookup, mid, sender)
        if not wanted:
            logger.info("[IG-UNSEND] unknown message", sender_id=sender)
            return False
        chat = await asyncio.to_thread(_erase_chat, sender, wanted)
        logs = await db.delete_client_message(f"ig_{sender}", lambda t: digest(t) == wanted) if db else 0
        await asyncio.to_thread(_forget, mid)
    except Exception as exc:  # noqa: BLE001 - iz saqlanib qoladi, qayta yuborilsa yana uriniladi
        logger.error("[IG-UNSEND] erase failed", sender_id=sender, error=type(exc).__name__)
        return False
    # Yigʻilgan maʼlumot oʻchirilgan xabardan boʻlishi mumkin: tarixdan qayta tiklanadi.
    dm_manager._state.pop(sender, None)
    logger.info("[IG-UNSEND] erased", sender_id=sender, chat=chat, logs=logs)
    return True


def mark_unsent(mid: str) -> None:
    _unsent.append(mid)
