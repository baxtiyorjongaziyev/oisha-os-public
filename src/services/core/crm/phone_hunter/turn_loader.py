"""Load chronological Telegram DM conversation turns from Telethon or Oisha DB."""
from __future__ import annotations

import logging
from typing import Any, List, Optional

from src.services.core.crm.phone_hunter.context_extractor import (
    ChatTurn,
    extract_shared_contact,
)

logger = logging.getLogger("OishaPhoneTurnLoader")


async def collect_recent_dm_turns(
    *, sender_id: Optional[int], sender_name: str, db: Any = None, client: Any = None, limit: int = 25
) -> List[ChatTurn]:
    """Fetch chronological DM turns from Telethon (preferred) or Oisha DB."""
    turns: List[ChatTurn] = []
    if client is not None and sender_id and hasattr(client, "get_messages"):
        try:
            msgs = await client.get_messages(int(sender_id), limit=limit)
            for m in reversed(list(msgs or [])):
                txt = (getattr(m, "raw_text", None) or getattr(m, "text", None) or "").strip()
                shared = extract_shared_contact(m)
                if shared and shared.phone not in txt:
                    txt = f"{txt} [Kontakt: {shared.full_name} {shared.phone}]".strip()
                if txt:
                    turns.append(ChatTurn("manager" if getattr(m, "out", False) else "client", txt, sender_name))
            if turns:
                return turns
        except Exception as exc:
            logger.debug("[PHONE-TURNS] Telethon get_messages skipped: %s", type(exc).__name__)

    if db is not None and sender_id and hasattr(db, "get_recent_messages"):
        try:
            rows = await db.get_recent_messages(int(sender_id), limit=limit)
            for item in rows or []:
                parts = item.get("parts") or []
                txt = str(parts[0].get("text") or "").strip() if parts else ""
                if txt:
                    role = "manager" if item.get("role") == "model" else "client"
                    turns.append(ChatTurn(role, txt, sender_name))
        except Exception as exc:
            logger.debug("[PHONE-TURNS] db.get_recent_messages skipped: %s", type(exc).__name__)
    return turns
