"""Knowledge store: facts with provenance, confirmation and conflict tracking.

`db` — har qanday obyekt: `async execute(sql, params) -> rows` va `async commit()`
(prodʼda `database_pool.DatabasePool`).
"""
from __future__ import annotations

from typing import Any

from src.services.core.knowledge.models import SENSITIVITY_ORDER, Fact
from src.time_utils import get_local_now

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS knowledge_facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        entity_name TEXT,
        fact_key TEXT NOT NULL,
        fact_value TEXT NOT NULL,
        confidence REAL DEFAULT 0.6,
        sensitivity TEXT DEFAULT 'internal',
        domain TEXT DEFAULT 'general',
        status TEXT DEFAULT 'new',
        source TEXT NOT NULL,
        source_ref TEXT,
        times_seen INTEGER DEFAULT 1,
        first_seen_at TEXT,
        last_seen_at TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_kf_entity ON knowledge_facts(entity_id, fact_key)",
    "CREATE INDEX IF NOT EXISTS idx_kf_domain ON knowledge_facts(domain)",
    "CREATE INDEX IF NOT EXISTS idx_kf_status ON knowledge_facts(status)",
    """CREATE TABLE IF NOT EXISTS knowledge_cursors (
        source TEXT PRIMARY KEY,
        cursor TEXT,
        updated_at TEXT
    )""",
]
CONFIRM_AFTER = 2
_ACTIVE = ("new", "confirmed")


def _get(row: Any, key: str, idx: int) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return row[idx]


class KnowledgeStore:
    def __init__(self, db: Any):
        self.db = db

    async def ensure_schema(self) -> None:
        for sql in _SCHEMA:
            await self.db.execute(sql, [])
        await self.db.commit()

    async def upsert(self, fact: Fact) -> str:
        """Faktni saqlaydi. Natija: 'inserted' | 'confirmed' | 'conflict'."""
        now = get_local_now().isoformat()
        rows = await self.db.execute(
            "SELECT id, fact_value, times_seen, confidence FROM knowledge_facts "
            "WHERE entity_id = ? AND fact_key = ? AND status IN ('new','confirmed','conflict')",
            [fact.entity_id, fact.fact_key],
        )
        same = [r for r in rows if str(_get(r, "fact_value", 1)).strip().lower()
                == fact.fact_value.strip().lower()]
        if same:
            row = same[0]
            seen = int(_get(row, "times_seen", 2) or 1) + 1
            conf = min(1.0, max(float(_get(row, "confidence", 3) or 0), fact.confidence) + 0.1)
            status = "confirmed" if seen >= CONFIRM_AFTER and len(rows) == 1 else None
            await self.db.execute(
                "UPDATE knowledge_facts SET times_seen = ?, confidence = ?, last_seen_at = ?, "
                "status = COALESCE(?, status) WHERE id = ?",
                [seen, conf, now, status, _get(row, "id", 0)],
            )
            await self.db.commit()
            return "confirmed"
        result = "inserted"
        new_status = "new"
        if rows:
            result = new_status = "conflict"
            await self.db.execute(
                "UPDATE knowledge_facts SET status = 'conflict' WHERE entity_id = ? AND fact_key = ? "
                "AND status IN ('new','confirmed')",
                [fact.entity_id, fact.fact_key],
            )
        await self.db.execute(
            "INSERT INTO knowledge_facts (entity_type, entity_id, entity_name, fact_key, fact_value, "
            "confidence, sensitivity, domain, status, source, source_ref, times_seen, first_seen_at, last_seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            [fact.entity_type, fact.entity_id, fact.entity_name, fact.fact_key, fact.fact_value,
             fact.confidence, fact.sensitivity, fact.domain, new_status, fact.source, fact.source_ref, now, now],
        )
        await self.db.commit()
        return result

    async def get_entity_context(
        self, entity_id: str, viewer: str = "team", limit: int = 20
    ) -> list[dict[str, Any]]:
        """Obyekt haqidagi faol faktlar. viewer='owner' boʻlsagina secret koʻrinadi."""
        max_level = SENSITIVITY_ORDER["secret" if viewer == "owner" else "internal"]
        rows = await self.db.execute(
            "SELECT fact_key, fact_value, confidence, sensitivity, status, source, source_ref "
            "FROM knowledge_facts WHERE entity_id = ? AND status IN (?, ?) "
            "ORDER BY confidence DESC, last_seen_at DESC",
            [entity_id, *_ACTIVE],
        )
        keys = ("fact_key", "fact_value", "confidence", "sensitivity", "status", "source", "source_ref")
        out = []
        for r in rows:
            item = {k: _get(r, k, i) for i, k in enumerate(keys)}
            if SENSITIVITY_ORDER.get(item["sensitivity"], 2) <= max_level:
                out.append(item)
        return out[:limit]

    async def list_conflicts(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self.db.execute(
            "SELECT entity_id, entity_name, fact_key, fact_value, source_ref FROM knowledge_facts "
            "WHERE status = 'conflict' ORDER BY entity_id, fact_key LIMIT ?",
            [limit],
        )
        keys = ("entity_id", "entity_name", "fact_key", "fact_value", "source_ref")
        return [{k: _get(r, k, i) for i, k in enumerate(keys)} for r in rows]

    async def get_cursor(self, source: str) -> str | None:
        rows = await self.db.execute("SELECT cursor FROM knowledge_cursors WHERE source = ?", [source])
        return str(_get(rows[0], "cursor", 0)) if rows else None

    async def set_cursor(self, source: str, cursor: str) -> None:
        now = get_local_now().isoformat()
        await self.db.execute(
            "INSERT INTO knowledge_cursors (source, cursor, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(source) DO UPDATE SET cursor = excluded.cursor, updated_at = excluded.updated_at",
            [source, cursor, now],
        )
        await self.db.commit()
