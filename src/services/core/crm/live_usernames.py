"""Xodimlarning hozirgi Telegram usernameʼi: guruhdagi xabarlaridan oʻzi aniqlanadi.

Xodim usernameni oʻzgartirsa (masalan @SigmonJonbranding -> @SigmonMenejer), kodda
yozilgani eskiradi va Oisha uni belgilaganda bildirishnoma bormaydi. Shuning uchun
Sotuv guruhini kuzatayotganda har xabar egasining Telegram ID si va usernameʼi
shu jadvalga yoziladi, jamoa roʻyxati esa ID boʻyicha eng soʻnggisini oladi.
"""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from typing import Dict, Iterable, Optional, Tuple

logger = logging.getLogger(__name__)

_TABLE = (
    "CREATE TABLE IF NOT EXISTS staff_tg_usernames ("
    "tg_user_id INTEGER PRIMARY KEY, username TEXT NOT NULL, seen_at TEXT NOT NULL)"
)


def _clean(username: Optional[str]) -> str:
    return str(username or "").strip().lstrip("@")


def record_seen(pairs: Iterable[Tuple[Optional[int], Optional[str]]], db_path: str) -> int:
    """(tg_user_id, username) juftlarini saqlaydi. Yozilganlar sonini qaytaradi."""
    rows = {}
    for uid, name in pairs:
        name = _clean(name)
        if uid and name:
            rows[int(uid)] = name
    if not rows or not db_path:
        return 0
    try:
        folder = os.path.dirname(db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            conn.execute(_TABLE)
            now = datetime.now(timezone.utc).isoformat()
            conn.executemany(
                "INSERT INTO staff_tg_usernames (tg_user_id, username, seen_at) VALUES (?, ?, ?) "
                "ON CONFLICT(tg_user_id) DO UPDATE SET username=excluded.username, seen_at=excluded.seen_at",
                [(uid, name, now) for uid, name in rows.items()],
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("[LIVE_USERNAMES] saqlab boʻlmadi: %s", exc)
        return 0
    return len(rows)


def read_seen(db_path: str) -> Dict[int, str]:
    """tg_user_id -> username (@ siz). Jadval boʻlmasa boʻsh."""
    if not db_path or not os.path.exists(db_path):
        return {}
    try:
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            rows = conn.execute("SELECT tg_user_id, username FROM staff_tg_usernames").fetchall()
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("[LIVE_USERNAMES] oʻqilmadi: %s", exc)
        return {}
    return {int(uid): str(name) for uid, name in rows if uid and name}
