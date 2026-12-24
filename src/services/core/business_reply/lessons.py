"""Mr.Jon koʻnikma sikli: bilim -> malaka -> koʻnikma.

- Bilim: `llm.STYLE_RULES` (farosat, balogʻat, adab qoidalari).
- Malaka: har qoralama "sinab koʻrish". Egasi oʻzi boshqacha javob yozsa, bu "xato":
  taklif va egasining haqiqiy javobi dars sifatida saqlanadi.
- Koʻnikma: oʻxshash yangi xabarda oldingi darslar promptga qaytadi ("yana sinab koʻrish"),
  takror-takror ishlatilib uslub oʻrnashadi. Taklif egasinikiga yaqin boʻlsa — muvaffaqiyat.
Darslarda raqam, havola va @username yashiriladi; sirli matn saqlanmaydi.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

from src.services.core.business_reply import style_memory

logger = logging.getLogger(__name__)

DRAFT_TTL = 12 * 3600  # qoralamadan keyin shu vaqt ichidagi egasi javobi solishtiriladi
SAME_RATIO = 0.85  # shundan yuqori oʻxshashlik — taklif toʻgʻri chiqqan
MAX_DRAFTS = 500
MAX_LESSONS = 2000

_drafts: "OrderedDict[int, Tuple[float, str, str]]" = OrderedDict()
_lessons: Optional[List[Tuple[Counter, str, str]]] = None
stats: Dict[str, int] = {"tries": 0, "hits": 0, "misses": 0}


def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def remember_draft(chat_id: int, client_text: str, draft_text: str) -> None:
    """Qoralama — sinab koʻrish. Egasi javobi bilan keyin solishtiriladi."""
    if not draft_text:
        return
    _drafts.pop(int(chat_id), None)
    _drafts[int(chat_id)] = (_now(), client_text[-600:], draft_text)
    stats["tries"] += 1
    while len(_drafts) > MAX_DRAFTS:
        _drafts.popitem(last=False)


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, " ".join(a.lower().split()), " ".join(b.lower().split())).ratio()


async def on_owner_reply(chat_id: int, owner_reply: str) -> Optional[str]:
    """Egasi javob yozdi: taklif bilan solishtirish. 'hit' | 'miss' | None."""
    entry = _drafts.pop(int(chat_id), None)
    if not entry or not owner_reply or _now() - entry[0] > DRAFT_TTL:
        return None
    _, client_text, draft_text = entry
    if similarity(draft_text, owner_reply) >= SAME_RATIO:
        stats["hits"] += 1
        return "hit"
    stats["misses"] += 1
    await _save(int(chat_id), client_text, draft_text, owner_reply)
    return "miss"


async def _conn() -> Any:
    from src.services.api_server.helpers import _maybe_await

    conn = await style_memory._conn()
    if conn is not None:
        await _maybe_await(conn.execute(
            "CREATE TABLE IF NOT EXISTS mrjon_reply_lessons ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, client_text TEXT NOT NULL, "
            "draft TEXT NOT NULL, owner_reply TEXT NOT NULL, ts REAL NOT NULL)"
        ))
    return conn


async def _save(chat_id: int, client_text: str, draft: str, owner_reply: str) -> None:
    from src.services.api_server.helpers import _maybe_await

    if any(style_memory._SECRET.search(t) for t in (client_text, draft, owner_reply)) or len(owner_reply) > 500:
        return
    try:
        conn = await _conn()
        if conn is None:
            return
        await _maybe_await(conn.execute(
            "INSERT INTO mrjon_reply_lessons (chat_id, client_text, draft, owner_reply, ts) VALUES (?, ?, ?, ?, ?)",
            (chat_id, client_text, draft, owner_reply, _now()),
        ))
        await _maybe_await(conn.commit())
        if _lessons is not None:
            _lessons.append((style_memory._tokens(client_text), draft, owner_reply))
            del _lessons[:-MAX_LESSONS]
    except Exception:
        logger.debug("[BIZ-LESSON] dars saqlanmadi", exc_info=True)


async def _load() -> List[Tuple[Counter, str, str]]:
    global _lessons
    if _lessons is not None:
        return _lessons
    from src.services.api_server.helpers import _maybe_await

    conn = await _conn()
    if conn is None:
        return []
    cursor = await _maybe_await(conn.execute(
        "SELECT client_text, draft, owner_reply FROM mrjon_reply_lessons ORDER BY ts DESC LIMIT ?", (MAX_LESSONS,)
    ))
    rows = list(await _maybe_await(cursor.fetchall()) or [])
    loaded = []
    for row in reversed(rows):
        c, d, r = (row["client_text"], row["draft"], row["owner_reply"]) if isinstance(row, dict) else row[:3]
        loaded.append((style_memory._tokens(str(c)), str(d), str(r)))
    _lessons = loaded
    return _lessons


async def relevant(client_text: str, k: int = 3) -> List[str]:
    """Yangi xabarga oʻxshash oldingi xatolar: 'taklif -> toʻgʻrisi' juftligi."""
    try:
        lessons = await asyncio.wait_for(_load(), 10)
    except Exception:
        logger.debug("[BIZ-LESSON] darslar oʻqilmadi", exc_info=True)
        return []
    query = style_memory._tokens(client_text)
    if not lessons or not query:
        return []
    df: Counter = Counter()
    for tokens, _, _ in lessons:
        df.update(set(tokens))
    n = len(lessons)
    scored = []
    for idx, (tokens, draft, reply) in enumerate(lessons):
        common = query.keys() & tokens.keys()
        if common:
            score = sum(math.log(1 + n / (1 + df[w])) for w in common) + idx / (10 * n)
            scored.append((score, draft, reply))
    scored.sort(key=lambda item: item[0], reverse=True)
    mask = style_memory._mask
    return [f"Mening taklifim: {mask(d)[:200]}\nBaxtiyorjon aslida: {mask(r)[:200]}" for _, d, r in scored[:k]]
