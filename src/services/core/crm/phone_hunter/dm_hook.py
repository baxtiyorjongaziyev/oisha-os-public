"""Real-time Telegram DM hooks for context-aware phone recovery and amoCRM binding."""
from __future__ import annotations

import logging
from typing import Any, List, Optional

from src.services.core.crm.phone_hunter.amo_binder import (
    BindResult,
    apply_ownership_to_amocrm,
    collect_recent_dm_turns,
)
from src.services.core.crm.phone_hunter.context_extractor import (
    OWNER_SELF,
    ChatTurn,
    classify_phones_in_context,
    extract_shared_contact,
    has_potential_phone_signal,
    scan_chat_history_for_phones,
)
from src.services.core.crm.privacy_exclusions import is_private_contact

logger = logging.getLogger("OishaPhoneDMHook")


def _gemini_key() -> str:
    try:
        from src.settings import settings

        secret = getattr(settings, "GEMINI_API_KEY", None)
        return secret.get_secret_value() if hasattr(secret, "get_secret_value") else str(secret or "")
    except Exception:
        return ""


async def recover_phone_from_dm_history(
    *,
    sender_id: Optional[int],
    sender_name: str,
    db: Any = None,
    client: Any = None,
    limit: int = 30,
) -> Optional[str]:
    """Recover the interlocutor's own phone number from prior DM history turns."""
    if not sender_id:
        return None
    turns = await collect_recent_dm_turns(
        sender_id=int(sender_id),
        sender_name=sender_name,
        db=db,
        client=client,
        limit=limit,
    )
    if not turns:
        return None
    items = await scan_chat_history_for_phones(
        turns,
        sender_id=int(sender_id),
        sender_name=sender_name,
        gemini_api_key=_gemini_key(),
    )
    for item in reversed(items):
        if item.owner_kind == OWNER_SELF and item.phone:
            return item.phone
    return None


async def _is_blocked_sender(crm: Any, db: Any, sender_id: Optional[int], sender_name: str, username: Optional[str]) -> bool:
    if is_private_contact(user_id=sender_id, username=username):
        return True
    from src.services.core.crm.non_client_filter import is_sender_marked_as_non_client

    is_nc, _ = await is_sender_marked_as_non_client(
        crm, user_id=sender_id, name=sender_name, db=db, username=username
    )
    return bool(is_nc)


async def process_dm_phone_event(
    event: Any,
    *,
    sender: Any,
    sender_name: str,
    message_text: str,
    msg_controller: Any,
    client: Any = None,
) -> List[BindResult]:
    """Inspect an incoming DM message for phone numbers/contacts and bind to amoCRM."""
    message = getattr(event, "message", None)
    if not has_potential_phone_signal(message_text, message):
        return []
    crm = getattr(getattr(msg_controller, "crm", None), "amocrm", None) if msg_controller else None
    db = getattr(msg_controller, "db", None) if msg_controller else None
    sender_id = getattr(sender, "id", None) or getattr(event, "sender_id", None)
    username = getattr(sender, "username", None)
    if crm is None or await _is_blocked_sender(crm, db, sender_id, sender_name, username):
        return []

    turns = await collect_recent_dm_turns(sender_id=sender_id, sender_name=sender_name, db=db, client=client, limit=12)
    if message_text and (not turns or turns[-1].text != message_text.strip()):
        turns.append(ChatTurn("client", message_text.strip(), sender_name))

    ownerships = await classify_phones_in_context(
        current_text=message_text or "",
        recent_turns=turns,
        sender_id=sender_id,
        sender_name=sender_name,
        shared_contact=extract_shared_contact(message),
        gemini_api_key=_gemini_key(),
    )
    if not ownerships:
        return []

    from src.database_pool import db_pool
    from src.services.core.crm.tg_amo_bridge.runtime import get_store

    bridge_store = get_store()
    return [
        await apply_ownership_to_amocrm(
            crm, item, sender_id=sender_id, username=username,
            sender_name=sender_name, db=db, db_pool=db_pool, bridge_store=bridge_store,
        )
        for item in ownerships
    ]
