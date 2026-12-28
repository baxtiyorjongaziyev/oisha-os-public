"""Dialoglar, xabarlar, zayavkalar va agent sozlamalari — lokal SQLite.

`web_auth_store` kabi alohida fayl (`data/chat_manager.db`): Turso uzilsa ham
kiruvchi xabarlar yoʻqolmaydi. Funksiyalar sinxron; async koddan
`asyncio.to_thread` orqali chaqiriladi. Yoʻl `OISHA_CHAT_DB_PATH` bilan
almashtiriladi (testlar uchun).
"""
from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional

from src.services.core.chat_manager.store_db import (
    CHANNELS,
    DEFAULT_SETTINGS,
    KNOWLEDGE_LIMIT,
    MAX_FOLLOWUPS,
    MODES,
    REQUEST_CATEGORIES,
    REQUEST_STATUSES,
    _KNOWLEDGE_BODY_MAX,
    _SETTING_LIMITS,
    _conn,
    _db_path,
    _row,
)
from src.services.core.chat_manager.store_extras import (
    _clean_knowledge,
    add_knowledge,
    delete_knowledge,
    get_settings,
    list_knowledge,
    list_requests,
    request_counts,
    set_request_lead,
    set_request_status,
    update_knowledge,
    update_settings,
    upsert_request,
)

_IG_REPLY_WINDOW = 24 * 3600
_IG_SEND_RESERVATION = 120
_IG_APOSTROPHES = str.maketrans({mark: "'" for mark in "‘’ʻʼ`´"})


def _instagram_fingerprint(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold().translate(_IG_APOSTROPHES)
    normalized = " ".join(re.findall(r"\w+(?:'\w+)*", value, flags=re.UNICODE)) or value.strip()
    return hashlib.sha256(normalized.encode()).hexdigest()


def reserve_instagram_reply(
    sender_id: str, text: str, *, now: float | None = None
) -> tuple[str, float] | None:
    """Bir mijozga bir xil avtojavobni atomik band qilish; matnni qayta saqlamaydi."""
    if not sender_id or not text.strip():
        return None
    ts = time.time() if now is None else now
    fingerprint = _instagram_fingerprint(text)
    expires = ts + _IG_SEND_RESERVATION
    with _conn() as c:
        # Boshlangʻich holatda ham joʻnatilgan oxirgi xabarlar hisobga olinadi.
        c.execute("BEGIN IMMEDIATE")
        c.execute("DELETE FROM instagram_reply_guards WHERE expires_at <= ?", (ts,))
        recent = c.execute(
            "SELECT m.text FROM dialog_messages m JOIN dialogs d ON d.id=m.dialog_id "
            "WHERE d.channel='instagram' AND d.external_id=? AND m.direction='out' "
            "AND m.author='ai' AND m.created_at>? ORDER BY m.created_at DESC",
            (sender_id, ts - _IG_REPLY_WINDOW),
        )
        if any(_instagram_fingerprint(row["text"]) == fingerprint for row in recent):
            return None
        inserted = c.execute(
            "INSERT OR IGNORE INTO instagram_reply_guards VALUES (?, ?, ?)",
            (sender_id, fingerprint, expires),
        )
        return (fingerprint, expires) if inserted.rowcount else None


def confirm_instagram_reply(sender_id: str, claim: tuple[str, float], *, now: float | None = None) -> bool:
    ts = time.time() if now is None else now
    fingerprint, expires = claim
    with _conn() as c:
        changed = c.execute(
            "UPDATE instagram_reply_guards SET expires_at=? "
            "WHERE external_id=? AND fingerprint=? AND expires_at=?",
            (ts + _IG_REPLY_WINDOW, sender_id, fingerprint, expires),
        )
        return bool(changed.rowcount)


def record_message(
    channel: str,
    external_id: str,
    text: str,
    *,
    direction: str = "in",
    author: str = "client",
    name: str = "",
    phone: str = "",
    now: Optional[float] = None,
) -> int:
    """Xabarni saqlaydi va dialog idʼsini qaytaradi.

    direction: "in" (mijoz) yoki "out" (AI qoralama / operator).
    author: "client", "ai_draft", "operator".
    """
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel: {channel}")
    text = (text or "").strip()
    if not text:
        raise ValueError("empty message")
    ts = now if now is not None else time.time()
    unread_inc = 1 if direction == "in" else 0
    # AI qoralamasi mijozga ketmaydi — dialog hali "javob kutmoqda" boʻlib qoladi.
    state_direction = "in" if author == "ai_draft" else direction
    with _conn() as c:
        c.execute(
            """
            INSERT INTO dialogs (channel, external_id, name, phone, last_text,
                                 last_direction, last_at, unread)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel, external_id) DO UPDATE SET
                name = CASE WHEN excluded.name != '' THEN excluded.name ELSE dialogs.name END,
                phone = CASE WHEN excluded.phone != '' THEN excluded.phone ELSE dialogs.phone END,
                last_text = excluded.last_text,
                last_direction = excluded.last_direction,
                last_at = excluded.last_at,
                unread = dialogs.unread + ?,
                followups_sent = CASE WHEN ? = 1 THEN 0 ELSE dialogs.followups_sent END
            """,
            (channel, str(external_id), name or "", phone or "", text[:300],
             state_direction, ts, unread_inc, unread_inc, unread_inc),
        )
        dialog_id = c.execute(
            "SELECT id FROM dialogs WHERE channel = ? AND external_id = ?",
            (channel, str(external_id)),
        ).fetchone()["id"]
        c.execute(
            "INSERT INTO dialog_messages (dialog_id, direction, author, text, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (dialog_id, direction, author, text[:4000], ts),
        )
    return int(dialog_id)


_FILTERS = {
    "all": "",
    "waiting": "AND last_direction = 'in'",
    "operator": "AND mode = 'operator'",
    "unread": "AND unread > 0",
}


def list_dialogs(
    *, filter_key: str = "all", query: str = "", limit: int = 100
) -> List[Dict[str, Any]]:
    clause = _FILTERS.get(filter_key)
    if clause is None:
        raise ValueError(f"unknown filter: {filter_key}")
    params: List[Any] = []
    if query.strip():
        clause += " AND (name LIKE ? OR last_text LIKE ? OR phone LIKE ?)"
        like = f"%{query.strip()}%"
        params += [like, like, like]
    params.append(max(1, min(limit, 500)))
    with _conn() as c:
        rows = c.execute(
            f"SELECT * FROM dialogs WHERE 1=1 {clause} ORDER BY last_at DESC LIMIT ?",  # nosec B608
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def dialog_counts() -> Dict[str, int]:
    with _conn() as c:
        return {
            key: c.execute(
                f"SELECT COUNT(*) FROM dialogs WHERE 1=1 {clause}"  # nosec B608
            ).fetchone()[0]
            for key, clause in _FILTERS.items()
        }


def get_dialog(dialog_id: int) -> Optional[Dict[str, Any]]:
    with _conn() as c:
        return _row(c.execute("SELECT * FROM dialogs WHERE id = ?", (dialog_id,)).fetchone())


def get_messages(dialog_id: int, limit: int = 200) -> List[Dict[str, Any]]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM (SELECT * FROM dialog_messages WHERE dialog_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?) ORDER BY created_at, id",
            (dialog_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def mark_read(dialog_id: int) -> None:
    with _conn() as c:
        c.execute("UPDATE dialogs SET unread = 0 WHERE id = ?", (dialog_id,))


def set_mode(dialog_id: int, mode: str) -> bool:
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode}")
    with _conn() as c:
        cur = c.execute("UPDATE dialogs SET mode = ? WHERE id = ?", (mode, dialog_id))
        return cur.rowcount > 0


def set_starred(dialog_id: int, starred: bool) -> bool:
    with _conn() as c:
        cur = c.execute(
            "UPDATE dialogs SET starred = ? WHERE id = ?", (int(starred), dialog_id)
        )
        return cur.rowcount > 0


def dialogs_needing_extraction(min_idle_sec: float = 300, now: Optional[float] = None,
                               limit: int = 20) -> List[Dict[str, Any]]:
    """Yangi mijoz xabari bor va kamida `min_idle_sec` jim turgan dialoglar."""
    ts = now if now is not None else time.time()
    with _conn() as c:
        rows = c.execute(
            """
            SELECT d.* FROM dialogs d
            WHERE d.last_at <= ?
              AND EXISTS (SELECT 1 FROM dialog_messages m WHERE m.dialog_id = d.id
                          AND m.direction = 'in' AND m.created_at > d.extracted_at)
            ORDER BY d.last_at LIMIT ?
            """,
            (ts - min_idle_sec, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def mark_extracted(dialog_id: int, now: Optional[float] = None) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE dialogs SET extracted_at = ? WHERE id = ?",
            (now if now is not None else time.time(), dialog_id),
        )


def dialogs_needing_followup(idle_sec: float = 86400, now: Optional[float] = None,
                             limit: int = 20) -> List[Dict[str, Any]]:
    """Operator javob bergan, keyin mijoz `idle_sec` jim qolgan AI-rejim dialoglari."""
    ts = now if now is not None else time.time()
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM dialogs WHERE mode = 'ai' AND last_direction = 'out' "
            "AND followups_sent < ? AND last_at <= ? ORDER BY last_at LIMIT ?",
            (MAX_FOLLOWUPS, ts - idle_sec, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def save_followup_draft(dialog_id: int, expected_last_at: float, text: str,
                        now: Optional[float] = None) -> bool:
    """Eslatma qoralamasini saqlaydi va kvotani shu tranzaksiyada sarflaydi.

    Generatsiya paytida mijoz yozgan, operator olgan yoki boshqa xabar kelgan
    boʻlsa (`last_at` oʻzgargan) — hech narsa yozilmaydi va False qaytadi.
    """
    text = (text or "").strip()
    if not text:
        return False
    ts = now if now is not None else time.time()
    with _conn() as c:
        cur = c.execute(
            "UPDATE dialogs SET followups_sent = followups_sent + 1, last_text = ?, "
            "last_direction = 'in', last_at = ? "
            "WHERE id = ? AND mode = 'ai' AND last_direction = 'out' "
            "AND last_at = ? AND followups_sent < ?",
            (text[:300], ts, dialog_id, expected_last_at, MAX_FOLLOWUPS),
        )
        if cur.rowcount == 0:
            return False
        c.execute(
            "INSERT INTO dialog_messages (dialog_id, direction, author, text, created_at) "
            "VALUES (?, 'out', 'ai_draft', ?, ?)",
            (dialog_id, text[:4000], ts),
        )
    return True


__all__ = [
    "CHANNELS", "DEFAULT_SETTINGS", "KNOWLEDGE_LIMIT", "MAX_FOLLOWUPS", "MODES",
    "REQUEST_CATEGORIES", "REQUEST_STATUSES",
    "_FILTERS", "_IG_APOSTROPHES", "_IG_REPLY_WINDOW", "_IG_SEND_RESERVATION",
    "_KNOWLEDGE_BODY_MAX", "_SETTING_LIMITS", "_clean_knowledge", "_conn",
    "_db_path", "_instagram_fingerprint", "_row",
    "add_knowledge", "confirm_instagram_reply", "delete_knowledge", "dialog_counts",
    "dialogs_needing_extraction", "dialogs_needing_followup", "get_dialog",
    "get_messages", "get_settings", "list_dialogs", "list_knowledge",
    "list_requests", "mark_extracted", "mark_read", "record_message",
    "request_counts", "reserve_instagram_reply", "save_followup_draft",
    "set_mode", "set_request_lead", "set_request_status", "set_starred",
    "update_knowledge", "update_settings", "upsert_request",
]
