"""Obuna-darvoza oqimlari (izoh -> DM -> obuna -> havola) va mijoz holati — lokal SQLite.

Sozlamalar admin sahifasidan (`/api/chat/instagram-oqimlar`) kodsiz oʻzgaradi.
`chat_manager.store` kabi alohida fayl: Turso uzilsa ham ishlaydi. Funksiyalar
sinxron; async koddan `asyncio.to_thread` orqali chaqiriladi. Yoʻl
`OISHA_IG_FLOW_DB_PATH` bilan almashtiriladi (testlar uchun).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional

SESSION_TTL_SEC = 7 * 86400  # Private Reply 7 kun ichida yuboriladi
_SHORTCODE = re.compile(r"^[\w-]{5,40}$")
_LIMITS = {"name": 80, "video_code": 40, "reel_shortcode": 40, "material_url": 500,
           "material_title": 120, "lead_niches": 400}
_TEXT_LIMIT = 640  # Instagram matnli xabar chegarasi 1000; zaxira bilan
_CARD_TITLES = {"not_following_text", "lead_offer_text"}  # tugmali kartochka sarlavhasi
_CARD_TITLE_LIMIT = 80
_MESSAGE_LIMIT = 1000  # Instagram matnli xabar chegarasi
MAX_ATTEMPTS = 3  # Private Reply rad etilsa, keyingi aylanishda qayta uriniladi

DEFAULT_TEXTS: Dict[str, str] = {
    "dm_text": "Assalomu alaykum! Materialni olish uchun sahifamizga obuna boʻling, keyin shu yerga «tayyor» deb yozing.",
    "public_ack": "Rahmat! Directʼga yozdim.",
    "not_following_text": "Hali obuna boʻlmagansiz. Obuna boʻlib, tugmani qayta bosing.",
    "material_text": "Rahmat! Mana material:",
    "lead_offer_text": "Brend nomingizni tekshiraylikmi?",
    "lead_name_ask": "Brend nomi qanday yoziladi?",
    "lead_niche_ask": "Qaysi sohada ishlaysiz?",
    "lead_phone_ask": "Telefon raqamingizni yozing, mutaxassis bogʻlanadi.",
    "lead_thanks": "Rahmat, raqamingizni oldim. Jamoamiz siz bilan bogʻlanadi.",
}
FIELDS = ("name", "keywords", "video_code", "reel_shortcode", "material_url", "material_title",
          "lead_enabled", "lead_niches", "active", *DEFAULT_TEXTS)


def _db_path() -> pathlib.Path:
    return pathlib.Path(os.getenv("OISHA_IG_FLOW_DB_PATH", "data/ig_follow_gate.db"))


def _conn() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ig_flows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            data TEXT NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ig_flow_comments (
            comment_id TEXT PRIMARY KEY,
            flow_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ig_flow_sessions (
            user_id TEXT PRIMARY KEY,
            flow_id INTEGER NOT NULL,
            state TEXT NOT NULL,
            data TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        """
    )
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Birinchi versiyada (#1333) yaratilgan jadvalga yangi ustunlar qoʻshiladi."""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(ig_flow_comments)")}
    if "status" not in have:  # eski yozuvlar DM ketgan deb hisoblanadi
        conn.execute("ALTER TABLE ig_flow_comments ADD COLUMN status TEXT NOT NULL DEFAULT 'sent'")
    if "attempts" not in have:
        conn.execute("ALTER TABLE ig_flow_comments ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1")


def _keywords(value: Any) -> List[str]:
    items = value if isinstance(value, list) else re.split(r"[,\n]", str(value or ""))
    out: List[str] = []
    for item in items:
        word = " ".join(str(item).lower().split())[:40]
        if word and word not in out:
            out.append(word)
    return out[:20]


def _flag(value: Any, default: bool) -> bool:
    """JSON "false" / "0" ham oʻchiq deb oʻqiladi."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def clean_flow(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Admin kiritgan maʼlumotni tekshiradi. Xato boʻlsa ValueError."""
    flow: Dict[str, Any] = {}
    for key, limit in _LIMITS.items():
        flow[key] = " ".join(str(raw.get(key) or "").split())[:limit]
    for key, default in DEFAULT_TEXTS.items():
        text = str(raw.get(key) if raw.get(key) is not None else default).strip()
        flow[key] = text[:_CARD_TITLE_LIMIT if key in _CARD_TITLES else _TEXT_LIMIT]
    flow["keywords"] = _keywords(raw.get("keywords"))
    flow["lead_enabled"] = _flag(raw.get("lead_enabled"), False)
    flow["active"] = _flag(raw.get("active"), True)
    if not flow["keywords"]:
        raise ValueError("Kamida bitta kalit soʻz kerak")
    if not flow["material_url"].startswith("https://"):
        raise ValueError("Material havolasi https:// bilan boshlansin")
    if flow["reel_shortcode"] and not _SHORTCODE.match(flow["reel_shortcode"]):
        raise ValueError("Reel kodi notoʻgʻri (masalan: DgYJeqgtWXb)")
    if len(flow["material_text"]) + 1 + len(flow["material_url"]) > _MESSAGE_LIMIT:
        raise ValueError("Havola va uning matni birga 1000 belgidan oshmasin")
    if not flow["dm_text"]:
        raise ValueError("Birinchi DM matni boʻsh boʻlmasin")
    flow["name"] = flow["name"] or flow["keywords"][0].upper()
    return flow


def _flow_row(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    return {"id": data["id"], **json.loads(data["data"]), "updated_at": data["updated_at"]}


def list_flows(active_only: bool = False) -> List[Dict[str, Any]]:
    with _conn() as conn:
        rows = conn.execute("SELECT * FROM ig_flows ORDER BY id").fetchall()
    flows = [_flow_row(r) for r in rows]
    return [f for f in flows if f.get("active")] if active_only else flows


def get_flow(flow_id: int) -> Optional[Dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM ig_flows WHERE id=?", (flow_id,)).fetchone()
    return _flow_row(row) if row else None


def _overlap(flow: Dict[str, Any], flow_id: Optional[int]) -> str:
    """Bir reelda bir xil kalit soʻzli ikkita faol oqim boʻlmasin."""
    if not flow["active"]:
        return ""
    for other in list_flows(active_only=True):
        same_scope = other.get("reel_shortcode", "") == flow["reel_shortcode"]
        common = set(other["keywords"]) & set(flow["keywords"])
        if other["id"] != flow_id and same_scope and common:
            return f"«{sorted(common)[0]}» kalit soʻzi «{other['name']}» oqimida bor"
    return ""


def save_flow(raw: Dict[str, Any], flow_id: Optional[int] = None) -> Dict[str, Any]:
    """updated_at berilsa va bazadagidan farq qilsa (boshqa oynada saqlangan), ConflictError."""
    flow = clean_flow(raw)
    clash = _overlap(flow, flow_id)
    if clash:
        raise ValueError(clash)
    data = json.dumps(flow, ensure_ascii=False)
    expected = raw.get("updated_at")
    with _conn() as conn:
        prev_updated: Optional[float] = None
        if flow_id is not None:
            prev_row = conn.execute("SELECT updated_at FROM ig_flows WHERE id=?", (flow_id,)).fetchone()
            if prev_row is not None:
                prev_updated = float(prev_row[0])
                if expected is not None and abs(prev_updated - float(expected)) > 1e-6:
                    raise ConflictError("Oqim boshqa oynada oʻzgartirilgan. Sahifani yangilang.")
        now_ts = time.time()
        if prev_updated is not None and now_ts <= prev_updated:
            now_ts = prev_updated + 0.001
        if flow_id is None:
            flow_id = conn.execute(
                "INSERT INTO ig_flows (data, updated_at) VALUES (?, ?)", (data, now_ts)
            ).lastrowid
        elif not conn.execute(
            "UPDATE ig_flows SET data=?, updated_at=? WHERE id=?", (data, now_ts, flow_id)
        ).rowcount:
            raise LookupError("Oqim topilmadi")
    return get_flow(int(flow_id)) or {}


def delete_flow(flow_id: int) -> bool:
    with _conn() as conn:
        return bool(conn.execute("DELETE FROM ig_flows WHERE id=?", (flow_id,)).rowcount)


class ConflictError(Exception):
    pass


def claim_comment(comment_id: str, flow_id: int) -> int:
    """Urinish raqami (1..MAX_ATTEMPTS) yoki 0: izoh band yoki tugagan.

    Holat yuborishdan OLDIN yoziladi; rad etilgan yuborish keyinroq qayta uriniladi.
    """
    with _conn() as conn:
        if conn.execute(
            "INSERT OR IGNORE INTO ig_flow_comments (comment_id, flow_id, created_at, status) "
            "VALUES (?, ?, ?, 'pending')",
            (comment_id, flow_id, time.time()),
        ).rowcount == 1:
            return 1
        if conn.execute(
            "UPDATE ig_flow_comments SET status='pending', attempts=attempts+1 "
            "WHERE comment_id=? AND status='failed' AND attempts<?", (comment_id, MAX_ATTEMPTS),
        ).rowcount != 1:
            return 0
        row = conn.execute("SELECT attempts FROM ig_flow_comments WHERE comment_id=?", (comment_id,)).fetchone()
        return int(row["attempts"])


def claim_checklist(key: str, attempt_key: str, *, confirmation: bool = False) -> bool:
    """Serialize per reader and limit unsuccessful retries per comment."""
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # A failed reader claim from the previous schema was never delivered.
        conn.execute("DELETE FROM ig_flow_comments WHERE comment_id=? AND status='failed'", (key,))
        if conn.execute("SELECT 1 FROM ig_flow_comments WHERE comment_id=?", (key,)).fetchone():
            return False
        now = time.time()
        # A new inbound confirmation explicitly requests a retry. The polling
        # limit still applies to comments, and sent/pending claims stay intact.
        if confirmation:
            conn.execute("DELETE FROM ig_flow_comments WHERE comment_id=? AND status='failed'", (attempt_key,))
        # Migrated tables default to 'sent' for historical records only.
        if not conn.execute(
            "INSERT INTO ig_flow_comments (comment_id,flow_id,created_at,status) VALUES (?,0,?,'pending') "
            "ON CONFLICT(comment_id) DO UPDATE SET attempts=attempts+1,status='pending' "
            "WHERE status='failed' AND attempts<?", (attempt_key, now, MAX_ATTEMPTS),
        ).rowcount:
            return False
        conn.execute(
            "INSERT INTO ig_flow_comments (comment_id,flow_id,created_at,status) VALUES (?,0,?,'pending')", (key, now),
        )
        return True


def finish_checklist(key: str, attempt_key: str, sent: bool, *, prompted: bool = False) -> None:
    with _conn() as conn:
        conn.execute("UPDATE ig_flow_comments SET status=? WHERE comment_id=?",
                     ("sent" if sent else "failed", attempt_key))
        if sent and not prompted:
            conn.execute("UPDATE ig_flow_comments SET status='sent' WHERE comment_id=?", (key,))
        else:
            conn.execute("DELETE FROM ig_flow_comments WHERE comment_id=? AND status='pending'", (key,))


def finish_comment(comment_id: str, sent: bool) -> None:
    with _conn() as conn:
        conn.execute("UPDATE ig_flow_comments SET status=? WHERE comment_id=?",
                     ("sent" if sent else "failed", comment_id))


def get_session(user_id: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    now = time.time() if now is None else now
    with _conn() as conn:
        row = conn.execute("SELECT * FROM ig_flow_sessions WHERE user_id=?", (user_id,)).fetchone()
    if not row or now - row["created_at"] > SESSION_TTL_SEC:
        return None
    return {"user_id": user_id, "flow_id": row["flow_id"], "state": row["state"],
            "data": json.loads(row["data"] or "{}"), "created_at": row["created_at"]}


def set_session(user_id: str, flow_id: int, state: str, data: Optional[Dict[str, Any]] = None,
                *, restart: bool = False) -> None:
    """restart=True: yangi izoh, 7 kunlik muddat qaytadan boshlanadi."""
    now, payload = time.time(), json.dumps(data or {}, ensure_ascii=False)
    with _conn() as conn:
        conn.execute(
            """INSERT INTO ig_flow_sessions (user_id, flow_id, state, data, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET flow_id=excluded.flow_id, state=excluded.state,
               data=excluded.data, updated_at=excluded.updated_at,
               created_at=CASE WHEN ? THEN excluded.created_at ELSE created_at END""",
            (user_id, flow_id, state, payload, now, now, 1 if restart else 0),
        )


def clear_session(user_id: str) -> None:
    with _conn() as conn:
        conn.execute("DELETE FROM ig_flow_sessions WHERE user_id=?", (user_id,))


def flow_stats() -> Dict[int, Dict[str, int]]:
    """Admin uchun: har oqimga nechta izoh va qaysi bosqichda nechta mijoz."""
    stats: Dict[int, Dict[str, int]] = {}
    with _conn() as conn:
        for row in conn.execute(
            "SELECT flow_id, COUNT(*) n FROM ig_flow_comments WHERE status='sent' GROUP BY flow_id"
        ):
            stats.setdefault(row["flow_id"], {})["comments"] = row["n"]
        for row in conn.execute(
            "SELECT flow_id, state, COUNT(*) n FROM ig_flow_sessions WHERE created_at>=? "
            "GROUP BY flow_id, state", (time.time() - SESSION_TTL_SEC,),
        ):
            stats.setdefault(row["flow_id"], {})[row["state"]] = row["n"]
    return stats


def sessions_in_state(state: str) -> List[Dict[str, Any]]:
    """amoCRMʼga hali yuborilmagan lidlar (jarayon toʻxtab qolgan boʻlsa)."""
    with _conn() as conn:
        rows = conn.execute("SELECT user_id FROM ig_flow_sessions WHERE state=?", (state,)).fetchall()
    return [s for s in (get_session(r["user_id"], now=0) for r in rows) if s]
