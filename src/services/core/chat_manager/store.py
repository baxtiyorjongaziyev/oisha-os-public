"""Dialoglar, xabarlar, zayavkalar va agent sozlamalari — lokal SQLite.

`web_auth_store` kabi alohida fayl (`data/chat_manager.db`): Turso uzilsa ham
kiruvchi xabarlar yo'qolmaydi. Funksiyalar sinxron; async koddan
`asyncio.to_thread` orqali chaqiriladi. Yo'l `OISHA_CHAT_DB_PATH` bilan
almashtiriladi (testlar uchun).
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sqlite3
import time
import unicodedata
from typing import Any, Dict, List, Optional

CHANNELS = ("telegram", "instagram")
MODES = ("ai", "operator")
REQUEST_CATEGORIES = {
    "lead": "Zayavka",
    "interested": "Qiziqqan mijoz",
    "complaint": "E'tiroz va shikoyat",
    "suggestion": "Taklif",
}
REQUEST_STATUSES = ("open", "taken", "done")

# docs/reveo-clone-spec.md 3.5 — panel "Sozlamalar → Agent" maydonlari.
DEFAULT_SETTINGS: Dict[str, Any] = {
    "auto_reply": False,
    "messages_per_reply": 1,
    "pause_before_reply_sec": 3,
    "pause_between_messages_sec": 0.7,
    "video_analysis": False,
    "follow_ups": False,
    "language": "uz",
    "agent_type": "balanced",
    "informativeness": 3,
    "reply_length": 3,
    "sales_goal": (
        "Lidni malakalash, savollarga javob berish va qiziqqan mijozni keyingi "
        "foydali qadamga olib borish."
    ),
    "offer_rules": (
        "Narx, kafolat, chegirma, muddat yoki to'lov shartini o'ylab topma. "
        "Javob joriy biznes ma'lumotiga bog'liq bo'lsa, menejerdan tasdiq so'ra."
    ),
    "qualification": (
        "Bir vaqtda bitta savol ber: ehtiyoj, muddat, byudjet, joylashuv yoki kontakt."
    ),
    "handoff": (
        "Mijoz odam, to'lov, shartnoma so'rasa yoki ma'lum faktlardan tashqari "
        "savol bersa — menejerga ber."
    ),
    "tone": "Do'stona, qisqa, hurmat bilan (siz).",
}
_SETTING_LIMITS = {
    "messages_per_reply": (1, 3),
    "pause_before_reply_sec": (0, 60),
    "pause_between_messages_sec": (0, 10),
    "informativeness": (1, 5),
    "reply_length": (1, 5),
}


def _db_path() -> pathlib.Path:
    return pathlib.Path(os.getenv("OISHA_CHAT_DB_PATH", "data/chat_manager.db"))


def _conn() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS dialogs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL,
            external_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT 'ai',
            starred INTEGER NOT NULL DEFAULT 0,
            unread INTEGER NOT NULL DEFAULT 0,
            last_text TEXT NOT NULL DEFAULT '',
            last_direction TEXT NOT NULL DEFAULT 'in',
            last_at REAL NOT NULL,
            extracted_at REAL NOT NULL DEFAULT 0,
            UNIQUE(channel, external_id)
        );
        CREATE TABLE IF NOT EXISTS dialog_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dialog_id INTEGER NOT NULL,
            direction TEXT NOT NULL,
            author TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_dialog_messages_dialog
            ON dialog_messages(dialog_id, created_at);
        CREATE TABLE IF NOT EXISTS instagram_reply_guards (
            external_id TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            expires_at REAL NOT NULL,
            PRIMARY KEY(external_id, fingerprint)
        );
        CREATE INDEX IF NOT EXISTS ix_instagram_reply_guards_expiry
            ON instagram_reply_guards(expires_at);
        CREATE TABLE IF NOT EXISTS chat_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dialog_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            summary TEXT NOT NULL,
            phone TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            amocrm_lead_id INTEGER,
            created_at REAL NOT NULL,
            UNIQUE(dialog_id, category)
        );
        CREATE TABLE IF NOT EXISTS agent_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            data TEXT NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            updated_at REAL NOT NULL
        );
        """
    )
    # 1-bosqich bazalarida bu ustun yo'q — bir martalik migratsiya.
    try:
        conn.execute("ALTER TABLE dialogs ADD COLUMN followups_sent INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise
    return conn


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


def _row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None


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
    """Xabarni saqlaydi va dialog id'sini qaytaradi.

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
    # AI qoralamasi mijozga ketmaydi — dialog hali "javob kutmoqda" bo'lib qoladi.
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
    """Kategoriya bo'yicha {total, open} — Zayavkalar kartalari uchun."""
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

KNOWLEDGE_LIMIT = 200
_KNOWLEDGE_BODY_MAX = 4000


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


# --- Proaktiv eslatmalar (faqat qoralama) ------------------------------------

MAX_FOLLOWUPS = 2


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
    bo'lsa (`last_at` o'zgargan) — hech narsa yozilmaydi va False qaytadi.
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
