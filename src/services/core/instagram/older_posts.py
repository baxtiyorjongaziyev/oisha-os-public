"""Eng yangi 25 tadan tashqaridagi postlar: har aylanishda bitta sahifa koʻriladi.

Izohlari ochilib, 7 kundan yangisi topilmagan post izohlar soni oʻzgarmaguncha
qayta ochilmaydi. Eski izohlarga javob yozilmaydi.
"""
from __future__ import annotations

import asyncio
from typing import Any

import structlog

from src.services.core.instagram.comment_ai import is_recent

logger = structlog.get_logger("InstagramOlderPosts")

_settled: dict[str, int] = {}  # post: yangi izohsiz koʻrilgandagi izohlar soni
_cursor = ""


def _next_cursor(page: dict) -> str:
    paging = page.get("paging") or {}
    return str((paging.get("cursors") or {}).get("after") or "") if paging.get("next") else ""


async def next_older_posts(client: Any, first_page: dict, skip_ids: set[str]) -> list[dict]:
    """Navbatdagi sahifadan izohlarini ochish kerak boʻlgan postlar. Oxiriga yetsa, boshidan boshlanadi."""
    global _cursor
    after = _cursor or _next_cursor(first_page)
    if not after:
        return []
    page = await asyncio.to_thread(client.list_media, limit=25, after=after)
    if not page.get("ok"):
        logger.warning("[META] Older posts page failed", error=str(page.get("error") or "")[:200])
        _cursor = ""
        return []
    _cursor = _next_cursor(page)
    return [
        media for media in page.get("data", [])
        if media.get("id") and str(media["id"]) not in skip_ids
        and media.get("comments_count") and _settled.get(str(media["id"])) != media["comments_count"]
    ]


def recent_comments(media: dict, comments: list[dict], *, complete: bool) -> list[dict]:
    """7 kundan yangi izohlar. Roʻyxat boʻsh yoki chala oʻqilgan boʻlsa, post keyin yana ochiladi."""
    recent = [c for c in comments if is_recent(c.get("timestamp"))]
    if complete and comments and not recent:
        _settled[str(media["id"])] = media["comments_count"]
    return recent
