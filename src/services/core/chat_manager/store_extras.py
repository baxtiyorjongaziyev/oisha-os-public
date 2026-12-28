"""AI Chat Manager — zayavkalar, agent sozlamalari va bilimlar bazasi CRUD."""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from src.services.core.chat_manager.store_db import (
    DEFAULT_SETTINGS,
    KNOWLEDGE_LIMIT,
    REQUEST_CATEGORIES,
    REQUEST_STATUSES,
    _KNOWLEDGE_BODY_MAX,
    _SETTING_LIMITS,
    _conn,
)


def upsert_request(dialog_id: int, category: str, summary: str, phone: str = "",
                   now: Optional[float] = None) -> tuple[int, bool]:
    """(request_id, yangi_mi). Bir dialogda bir kategoriya — bitta zayavka."""
    if category not in REQUEST_CATEGORIES:
        raise ValueError(f"unknown category: {category}")
    ts = now if now is not None else time.time()
    with _conn() as c:
        existing = c.execute(
            "SELECT id FROM chat_requests WHERE dialog_id = ? AND category = ?",
            (dialog_id, category),
        ).fetchone()
        if existing:
            c.execute(
                "UPDATE chat_requests SET summary = ?, "
                "phone = CASE WHEN ? != '' THEN ? ELSE phone END WHERE id = ?",
                (summary[:500], phone, phone, existing["id"]),
            )
            return int(existing["id"]), False
        cur = c.execute(
            "INSERT INTO chat_requests (dialog_id, category, summary, phone, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (dialog_id, category, summary[:500], phone, ts),
        )
        return int(cur.lastrowid), True


def set_request_lead(request_id: int, lead_id: int) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE chat_requests SET amocrm_lead_id = ? WHERE id = ?", (lead_id, request_id)
        )


def list_requests(
    dialog_id: Optional[int] = None,
    *,
    category: str = "",
    status: str = "",
    has_phone: Optional[bool] = None,
    query: str = "",
    limit: int = 300,
) -> List[Dict[str, Any]]:
    if category and category not in REQUEST_CATEGORIES:
        raise ValueError(f"unknown category: {category}")
    if status and status not in REQUEST_STATUSES:
        raise ValueError(f"unknown status: {status}")
    where: List[str] = []
    params: List[Any] = []
    if dialog_id is not None:
        where.append("r.dialog_id = ?")
        params.append(dialog_id)
    if category:
        where.append("r.category = ?")
        params.append(category)
    if status:
        where.append("r.status = ?")
        params.append(status)
    if has_phone is True:
        where.append("r.phone != ''")
    elif has_phone is False:
        where.append("r.phone = ''")
    if query.strip():
        where.append("(d.name LIKE ? OR r.summary LIKE ? OR r.phone LIKE ?)")
        like = f"%{query.strip()}%"
        params += [like, like, like]
    sql = (
        "SELECT r.*, d.name, d.channel, d.external_id FROM chat_requests r "
        "JOIN dialogs d ON d.id = r.dialog_id"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    params.append(max(1, min(limit, 1000)))
    with _conn() as c:
        rows = c.execute(sql + " ORDER BY r.created_at DESC LIMIT ?", params).fetchall()
    return [dict(r) for r in rows]


def request_counts() -> Dict[str, Dict[str, int]]:
    """Kategoriya boʻyicha {total, open} — Zayavkalar kartalari uchun."""
    counts = {key: {"total": 0, "open": 0} for key in REQUEST_CATEGORIES}
    with _conn() as c:
        rows = c.execute(
            "SELECT category, COUNT(*) AS total, "
            "SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_count "
            "FROM chat_requests GROUP BY category"
        ).fetchall()
    for row in rows:
        if row["category"] in counts:
            counts[row["category"]] = {"total": row["total"], "open": row["open_count"] or 0}
    return counts


def set_request_status(request_id: int, status: str) -> bool:
    if status not in REQUEST_STATUSES:
        raise ValueError(f"unknown status: {status}")
    with _conn() as c:
        cur = c.execute(
            "UPDATE chat_requests SET status = ? WHERE id = ?", (status, request_id)
        )
        return cur.rowcount > 0


def get_settings() -> Dict[str, Any]:
    with _conn() as c:
        row = c.execute("SELECT data FROM agent_settings WHERE id = 1").fetchone()
    stored = json.loads(row["data"]) if row else {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}


def update_settings(changes: Dict[str, Any]) -> Dict[str, Any]:
    unknown = set(changes) - set(DEFAULT_SETTINGS)
    if unknown:
        raise ValueError(f"unknown settings: {sorted(unknown)}")
    merged = get_settings()
    for key, value in changes.items():
        default = DEFAULT_SETTINGS[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be bool")
        elif isinstance(default, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} must be a number")
            low, high = _SETTING_LIMITS[key]
            if not low <= value <= high:
                raise ValueError(f"{key} must be between {low} and {high}")
            value = int(value) if isinstance(default, int) else float(value)
        else:
            if not isinstance(value, str) or len(value) > 2000:
                raise ValueError(f"{key} must be text up to 2000 chars")
            value = value.strip()
        merged[key] = value
    with _conn() as c:
        c.execute(
            "INSERT INTO agent_settings (id, data, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
            (json.dumps(merged, ensure_ascii=False), time.time()),
        )
    return merged


# --- Bilimlar bazasi ---------------------------------------------------------


def _clean_knowledge(title: str, body: str) -> tuple[str, str]:
    title, body = (title or "").strip(), (body or "").strip()
    if not title or len(title) > 200:
        raise ValueError("title must be 1-200 chars")
    if not body or len(body) > _KNOWLEDGE_BODY_MAX:
        raise ValueError(f"body must be 1-{_KNOWLEDGE_BODY_MAX} chars")
    return title, body


def list_knowledge() -> List[Dict[str, Any]]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM knowledge ORDER BY title COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def add_knowledge(title: str, body: str) -> int:
    title, body = _clean_knowledge(title, body)
    with _conn() as c:
        if c.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0] >= KNOWLEDGE_LIMIT:
            raise ValueError(f"knowledge base is limited to {KNOWLEDGE_LIMIT} entries")
        cur = c.execute(
            "INSERT INTO knowledge (title, body, updated_at) VALUES (?, ?, ?)",
            (title, body, time.time()),
        )
        return int(cur.lastrowid)


def update_knowledge(entry_id: int, title: str, body: str) -> bool:
    title, body = _clean_knowledge(title, body)
    with _conn() as c:
        cur = c.execute(
            "UPDATE knowledge SET title = ?, body = ?, updated_at = ? WHERE id = ?",
            (title, body, time.time(), entry_id),
        )
        return cur.rowcount > 0


def delete_knowledge(entry_id: int) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM knowledge WHERE id = ?", (entry_id,)).rowcount > 0
