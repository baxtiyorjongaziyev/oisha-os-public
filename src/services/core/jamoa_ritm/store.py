"""Hamroh xotirasi: jamoa guruhidagi xabarlar va jadval yuborilganlik jurnali.

Barcha yozuvlar ``database_pool.db_pool`` orqali o'tadi (Turso/SQLite). Testlar uchun
``execute(query, params)`` va ``commit()`` ga ega istalgan async obyekt berilishi mumkin.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

MAX_TEXT = 2000
ROLE_MEMBER = "azo"      # jamoa a'zosining xabari
ROLE_HAMROH = "hamroh"   # Hamroh'ning mention'ga javobi
ROLE_RITM = "ritm"       # jadval bo'yicha yuborilgan ritm xabari

MEMBER_MAX_AGE_SECONDS = 60 * 24 * 3600  # 60 kun yozmagan aʼzo roʻyxatdan tushadi

SLOT_CLAIMED = "claimed"     # yuborish boshlandi (natija hali noma'lum)
SLOT_SENT = "sent"           # Telegram qabul qildi
SLOT_UNCERTAIN = "uncertain"  # natija noaniq: qayta yuborilmaydi, log'da ko'rinadi

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS jamoa_xabarlar (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        message_id INTEGER,
        user_id INTEGER,
        user_name TEXT,
        text TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'azo',
        created_at INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_jamoa_xabarlar_chat_time "
    "ON jamoa_xabarlar(chat_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS jamoa_ritm_log (
        slot TEXT NOT NULL,
        sana TEXT NOT NULL,
        sent_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'sent',
        PRIMARY KEY (slot, sana)
    )
    """,
    # Guruhda yozgan aʼzolar: Hamroh usernameʼni toʻqimasin, shu yerdan olsin.
    """
    CREATE TABLE IF NOT EXISTS jamoa_azolar (
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        full_name TEXT,
        username TEXT,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (chat_id, user_id)
    )
    """,
)


def _row_get(row: Any, key: str, index: int) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return row[index]


class JamoaStore:
    def __init__(self, db: Any = None):
        self._db = db
        self._ready = False

    def _conn(self) -> Any:
        if self._db is None:
            from src.database_pool import db_pool

            self._db = db_pool
        return self._db

    async def _exec(self, sql: str, params: tuple = (), *, write: bool = False) -> list:
        db = self._conn()
        rows = await db.execute(sql, list(params))
        if write:
            await db.commit()
        return list(rows or [])

    async def initialize(self) -> None:
        if self._ready:
            return
        for statement in _SCHEMA:
            await self._exec(statement, write=True)
        self._ready = True

    async def save_message(
        self,
        *,
        chat_id: int,
        text: str,
        user_id: Optional[int] = None,
        user_name: str = "",
        message_id: Optional[int] = None,
        role: str = ROLE_MEMBER,
        ts: Optional[int] = None,
    ) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        await self.initialize()
        await self._exec(
            "INSERT INTO jamoa_xabarlar "
            "(chat_id, message_id, user_id, user_name, text, role, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(chat_id),
                message_id,
                user_id,
                (user_name or "")[:120],
                clean[:MAX_TEXT],
                role,
                int(ts if ts is not None else time.time()),
            ),
            write=True,
        )

    async def recent_messages(self, chat_id: int, since_ts: int, limit: int = 300) -> list[dict]:
        """``since_ts`` dan keyingi xabarlar, eskisidan yangisiga (oxirgi ``limit`` tasi)."""
        await self.initialize()
        rows = await self._exec(
            "SELECT user_name, text, role, created_at FROM jamoa_xabarlar "
            "WHERE chat_id = ? AND created_at >= ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(chat_id), int(since_ts), int(limit)),
        )
        items = [
            {
                "user_name": _row_get(r, "user_name", 0) or "",
                "text": _row_get(r, "text", 1) or "",
                "role": _row_get(r, "role", 2) or ROLE_MEMBER,
                "created_at": int(_row_get(r, "created_at", 3) or 0),
            }
            for r in rows
        ]
        items.reverse()
        return items

    async def member_texts(self, chat_id: int, user_id: int, since_ts: int, limit: int = 5) -> list[str]:
        """Bitta aʼzoning oxirgi gaplari, eskisidan yangisiga."""
        await self.initialize()
        rows = await self._exec(
            "SELECT text FROM jamoa_xabarlar WHERE chat_id = ? AND user_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(chat_id), int(user_id), int(since_ts), int(limit)),
        )
        return [str(_row_get(r, "text", 0) or "")[:200] for r in reversed(list(rows))]

    async def save_member(
        self,
        *,
        chat_id: int,
        user_id: int,
        full_name: str = "",
        username: str = "",
        ts: Optional[int] = None,
    ) -> None:
        """Guruh aʼzosi (ism + Telegram username). Eskiroq xabar yangisini bosib ketmaydi."""
        if not user_id:
            return
        await self.initialize()
        await self._exec(
            "INSERT INTO jamoa_azolar (chat_id, user_id, full_name, username, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET full_name = excluded.full_name, "
            "username = excluded.username, updated_at = excluded.updated_at "
            "WHERE excluded.updated_at >= jamoa_azolar.updated_at",
            (
                int(chat_id),
                int(user_id),
                (full_name or "")[:120],
                (username or "").lstrip("@")[:64],
                int(ts if ts is not None else time.time()),
            ),
            write=True,
        )

    async def members(
        self, chat_ids: list[int], limit: int = 200, *, max_age_seconds: int = MEMBER_MAX_AGE_SECONDS
    ) -> list[dict]:
        """Berilgan guruhlarda yaqinda yozgan aʼzolar (eng yangilari birinchi).

        ``max_age_seconds`` dan oldin oxirgi marta yozgan aʼzo qaytarilmaydi: guruhdan chiqqan
        yoki usernameʼini almashtirgan odam eski username bilan belgilanmasin.
        """
        ids = [int(c) for c in chat_ids if c]
        if not ids:
            return []
        await self.initialize()
        since = int(time.time()) - int(max_age_seconds)
        rows: list = []
        for chat_id in ids:
            rows.extend(await self._exec(
                "SELECT user_id, full_name, username, updated_at FROM jamoa_azolar "
                "WHERE chat_id = ? AND updated_at >= ? ORDER BY updated_at DESC LIMIT ?",
                (chat_id, since, int(limit)),
            ))
        rows.sort(key=lambda r: int(_row_get(r, "updated_at", 3) or 0), reverse=True)
        seen: set[int] = set()
        out = []
        for r in rows:
            uid = int(_row_get(r, "user_id", 0) or 0)
            if uid in seen:
                continue
            seen.add(uid)
            if len(out) >= limit:
                break
            out.append({
                "user_id": uid,
                "full_name": _row_get(r, "full_name", 1) or "",
                "username": _row_get(r, "username", 2) or "",
            })
        return out

    async def count_by_role(self, chat_id: int, since_ts: int) -> dict[str, int]:
        """Davr uchun to'liq hisob (transkript chegarasidan mustaqil): ``{role: soni}``."""
        await self.initialize()
        rows = await self._exec(
            "SELECT role, COUNT(*) AS soni FROM jamoa_xabarlar "
            "WHERE chat_id = ? AND created_at >= ? GROUP BY role",
            (int(chat_id), int(since_ts)),
        )
        return {str(_row_get(r, "role", 0)): int(_row_get(r, "soni", 1) or 0) for r in rows}

    async def slot_status(self, slot: str, sana: str) -> Optional[str]:
        await self.initialize()
        rows = await self._exec(
            "SELECT status FROM jamoa_ritm_log WHERE slot = ? AND sana = ?", (slot, sana)
        )
        return str(_row_get(rows[0], "status", 0)) if rows else None

    async def was_sent(self, slot: str, sana: str) -> bool:
        """Slot bo'yicha har qanday yozuv (da'vo ham) qayta yuborishni taqiqlaydi."""
        return await self.slot_status(slot, sana) is not None

    async def claim_slot(self, slot: str, sana: str) -> bool:
        """Yuborishdan OLDIN slotni band qiladi. Allaqachon yozuv bo'lsa ``False``."""
        if await self.was_sent(slot, sana):
            return False
        await self._exec(
            "INSERT OR IGNORE INTO jamoa_ritm_log (slot, sana, sent_at, status) VALUES (?, ?, ?, ?)",
            (slot, sana, int(time.time()), SLOT_CLAIMED),
            write=True,
        )
        return True

    async def set_slot_status(self, slot: str, sana: str, status: str) -> None:
        await self.initialize()
        await self._exec(
            "UPDATE jamoa_ritm_log SET status = ?, sent_at = ? WHERE slot = ? AND sana = ?",
            (status, int(time.time()), slot, sana),
            write=True,
        )

    async def release_slot(self, slot: str, sana: str) -> None:
        """Yuborilmagani aniq bo'lsa da'voni bekor qiladi (keyingi aylanishda qayta urinadi)."""
        await self.initialize()
        await self._exec(
            "DELETE FROM jamoa_ritm_log WHERE slot = ? AND sana = ?", (slot, sana), write=True
        )

    async def mark_sent(self, slot: str, sana: str) -> None:
        await self.claim_slot(slot, sana)
        await self.set_slot_status(slot, sana, SLOT_SENT)

    async def prune(self, older_than_ts: int) -> None:
        """Eski xabarlarni o'chiradi (xotira cheksiz o'smasin)."""
        await self.initialize()
        await self._exec(
            "DELETE FROM jamoa_xabarlar WHERE created_at < ?", (int(older_than_ts),), write=True
        )
