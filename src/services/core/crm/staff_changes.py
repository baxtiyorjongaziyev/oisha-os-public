"""Xodimlar oʻzgarishi jurnali: ishga olingan va ishdan ketganlar (egasi, 2026-12-11).

``team_roster`` dagi ``CANONICAL_STAFF`` kodda turadi. Egasi Oisha orqali
"X ishga kirdi" yoki "X ishdan ketdi" desa, oʻzgarish shu jadvalga yoziladi va
``get_active_staff`` uni darhol hisobga oladi: deploy yoki kod tahriri kerak emas.

Jadval ``data/crm_dialer.db`` da (sotuvchilar jadvali bilan bir joyda) turadi.
Yozuvlar oʻchirilmaydi: qayta ishga olinsa ``action`` yangilanadi.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import date
from typing import Any, Dict, Iterable, Optional

logger = logging.getLogger(__name__)

class StaffChangesUnavailable(RuntimeError):
    """Xodimlar oʻzgarishi jadvali mavjud, lekin oʻqib boʻlmadi."""


HIRED = "hired"
LEFT = "left"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS team_staff_changes (
    slug TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'specialist',
    title TEXT NOT NULL DEFAULT '',
    tg_user_id INTEGER,
    tg_username TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    aliases TEXT NOT NULL DEFAULT '[]',
    changed_on TEXT NOT NULL,
    changed_by TEXT NOT NULL DEFAULT ''
)
"""


def _connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    return conn


def read_changes(db_path: str) -> Dict[str, Dict[str, Any]]:
    """``slug -> yozuv``. Jadval yoki baza boʻlmasa boʻsh lugʻat (xato koʻtarilmaydi)."""
    if not db_path or not os.path.exists(db_path):
        return {}
    try:
        conn = sqlite3.connect(db_path, timeout=3.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM team_staff_changes").fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}
        # Baza bor, lekin oʻqib boʻlmadi: ketganlar faol boʻlib qolmasligi uchun xato koʻtariladi
        # (masalan, telegram_mcp.policy bunda jamoa chatlarini tasdiqsiz qilmaydi).
        raise StaffChangesUnavailable(str(exc)) from exc
    except sqlite3.Error as exc:
        raise StaffChangesUnavailable(str(exc)) from exc
    result: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        try:
            item["aliases"] = tuple(json.loads(item.get("aliases") or "[]"))
        except ValueError:
            item["aliases"] = ()
        result[str(item["slug"]).lower()] = item
    return result


def _upsert(db_path: str, record: Dict[str, Any]) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            "INSERT INTO team_staff_changes (slug, action, name, role, title, tg_user_id, tg_username,"
            " phone, aliases, changed_on, changed_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(slug) DO UPDATE SET action = excluded.action, name = excluded.name,"
            " role = excluded.role, title = excluded.title, tg_user_id = excluded.tg_user_id,"
            " tg_username = excluded.tg_username, phone = excluded.phone, aliases = excluded.aliases,"
            " changed_on = excluded.changed_on, changed_by = excluded.changed_by",
            (
                record["slug"], record["action"], record["name"], record.get("role") or "specialist",
                record.get("title") or "", record.get("tg_user_id"), record.get("tg_username") or "",
                record.get("phone") or "", json.dumps(list(record.get("aliases") or ()), ensure_ascii=False),
                record.get("changed_on") or date.today().isoformat(), record.get("changed_by") or "",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def record_hire(
    db_path: str,
    *,
    slug: str,
    name: str,
    role: str,
    title: str,
    tg_user_id: Optional[int] = None,
    tg_username: str = "",
    phone: str = "",
    aliases: Iterable[str] = (),
    changed_by: str = "",
) -> None:
    _upsert(db_path, {
        "slug": slug, "action": HIRED, "name": name, "role": role, "title": title,
        "tg_user_id": tg_user_id, "tg_username": tg_username, "phone": phone,
        "aliases": tuple(aliases), "changed_by": changed_by,
    })


def record_leave(
    db_path: str,
    *,
    slug: str,
    name: str,
    role: str = "specialist",
    title: str = "",
    tg_user_id: Optional[int] = None,
    tg_username: str = "",
    changed_by: str = "",
) -> None:
    _upsert(db_path, {
        "slug": slug, "action": LEFT, "name": name, "role": role, "title": title,
        "tg_user_id": tg_user_id, "tg_username": tg_username, "changed_by": changed_by,
    })


def left_slugs(db_path: str) -> set[str]:
    return {slug for slug, row in read_changes(db_path).items() if row.get("action") == LEFT}


def left_tg_ids(db_path: str) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for row in read_changes(db_path).values():
        if row.get("action") == LEFT and row.get("tg_user_id"):
            out[int(row["tg_user_id"])] = str(row.get("name") or "")
    return out


def hired_rows(db_path: str) -> list[Dict[str, Any]]:
    return [row for row in read_changes(db_path).values() if row.get("action") == HIRED]
