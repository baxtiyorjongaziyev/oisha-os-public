"""Ingest runner: source -> extractor -> store, incremental via cursor (shadow mode)."""
from __future__ import annotations

import logging
import os
from typing import Any

from src.services.core.knowledge import source_amocrm
from src.services.core.knowledge.extractor import LLMCall, extract_facts
from src.services.core.knowledge.store import KnowledgeStore

logger = logging.getLogger(__name__)


def ingest_enabled() -> bool:
    return os.getenv("KNOWLEDGE_INGEST_ENABLED", "0").strip().lower() in {"1", "true", "yes"}


async def run_amocrm_ingest(
    store: KnowledgeStore, client: Any, llm: LLMCall | None = None, limit: int = 50
) -> dict[str, int]:
    """Bir marta yigʻish. Natija: hujjatlar va fakt hisoblari."""
    await store.ensure_schema()
    since = int(await store.get_cursor(source_amocrm.SOURCE) or 0)
    docs = await source_amocrm.fetch_docs(client, since, limit=limit)
    stats = {"docs": len(docs), "inserted": 0, "confirmed": 0, "conflict": 0}
    max_ts = since
    for doc in docs:
        for fact in await extract_facts(doc.text, source_amocrm.SOURCE, doc.source_ref, llm=llm):
            stats[await store.upsert(fact)] += 1
        max_ts = max(max_ts, doc.updated_at)
    if max_ts > since:
        # +1: bir xil updated_at qayta olinmasin
        await store.set_cursor(source_amocrm.SOURCE, str(max_ts + 1))
    logger.info("[KNOWLEDGE] amocrm ingest: %s", stats)
    return stats
