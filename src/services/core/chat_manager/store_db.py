"""AI Chat Manager SQLite ulanishi, sxemasi va sozlamalar konstantalari."""
from __future__ import annotations

import os
import pathlib
import sqlite3
from typing import Any, Dict, Optional

CHANNELS = ("telegram", "instagram")
MODES = ("ai", "operator")
REQUEST_CATEGORIES = {
    "lead": "Zayavka",
    "interested": "Qiziqqan mijoz",
    "complaint": "Eʼtiroz va shikoyat",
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
        "Narx, kafolat, chegirma, muddat yoki toʻlov shartini oʻylab topma. "
        "Javob joriy biznes maʼlumotiga bogʻliq boʻlsa, menejerdan tasdiq soʻra."
    ),
    "qualification": (
        "Bir vaqtda bitta savol ber: ehtiyoj, muddat, byudjet, joylashuv yoki kontakt."
    ),
    "handoff": (
        "Mijoz odam, toʻlov, shartnoma soʻrasa yoki maʼlum faktlardan tashqari "
        "savol bersa — menejerga ber."
    ),
    "tone": "Doʻstona, qisqa, hurmat bilan (siz).",
}
_SETTING_LIMITS = {
    "messages_per_reply": (1, 3),
    "pause_before_reply_sec": (0, 60),
    "pause_between_messages_sec": (0, 10),
    "informativeness": (1, 5),
    "reply_length": (1, 5),
}

KNOWLEDGE_LIMIT = 200
_KNOWLEDGE_BODY_MAX = 4000
MAX_FOLLOWUPS = 2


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
    # 1-bosqich bazalarida bu ustun yoʻq — bir martalik migratsiya.
    try:
        conn.execute("ALTER TABLE dialogs ADD COLUMN followups_sent INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise
    return conn


def _row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None
