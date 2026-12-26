"""Business bot updates of accounts other than the owner's. They never reach the owner's reply flow."""
from __future__ import annotations

import logging
import time
import uuid

from . import data, enabled

logger = logging.getLogger(__name__)
TYPES = ("business_connection", "business_message", "edited_business_message", "deleted_business_messages")
_CLOSED = {142, 143}  # amoCRM: yutilgan va yutqazilgan
_WAIT_SECONDS = 24 * 3600
_KINDS = ("photo", "voice", "audio", "video", "video_note", "document", "sticker", "location", "contact")
_waiting: dict[tuple[int, int], dict] = {}  # (seller, chat) -> name and time only, never text


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _seconds(value) -> int:
    return int(value.timestamp()) if hasattr(value, "timestamp") else _int(value)


def _user(connection) -> int:
    return _int((connection.get("user") or {}).get("id")) or _int(connection.get("user_id"))


def is_seller(user_id) -> bool:
    from ..seller_field import is_mapped_seller

    return bool(user_id) and is_mapped_seller(user_id)


async def _connected_user(kind, body) -> int:
    """Whose account the update belongs to. 0: nobody could say."""
    if kind == "business_connection":
        return _user(body)
    from ...business_reply import handler

    connection = str(body.get("business_connection_id") or "")
    cached = _user(handler._connection(connection))
    if cached and not is_seller(cached):
        return cached
    if enabled():  # the stored state comes before the cache: it knows about a disconnect
        try:
            known = await data.account(await data.store(), connection)
        except Exception as exc:  # the owner's own messages must not depend on this table
            logger.warning("[SELLER-CHATS] account lookup failed: %s", type(exc).__name__)
            known = None
        if known:
            return known["seller"] if known["active"] else -1
    return cached or _user(await handler._resolve_connection(connection))


async def handle(kind, update):
    """None: the owner's own account, the existing flow continues. Otherwise the update ends here."""
    from src.settings import settings

    if kind not in TYPES:
        return None
    body = update.get(kind) or {}
    user = await _connected_user(kind, body)
    if not user or user == _int(getattr(settings, "OWNER_ID", 0)):
        return None  # an unknown account is refused by the owner's flow itself
    if not enabled() or not is_seller(user):
        return {"ok": True, "handled": False, "reason": "connection_refused"}
    db = await data.store()
    if kind == "business_connection":
        await data.set_account(db, str(body.get("id") or ""), user, body.get("is_enabled", True))
        return {"ok": True, "handled": True, "update_type": kind}
    if kind == "deleted_business_messages":
        chat = _int((body.get("chat") or {}).get("id"))
        if (await data.link(db, user, chat) or {}).get("lead"):
            await data.erase(db, user, chat, [m for m in map(_int, body.get("message_ids") or []) if m > 0])
        return {"ok": True, "handled": True, "update_type": kind}
    return {"ok": True, "update_type": kind, **await _message(db, user, body)}


def _personal(chat) -> bool:
    """Staff, bots, groups and people the owner excluded are not clients."""
    from ..privacy_exclusions import is_private_chat, is_private_contact
    from ..team_roster import get_active_staff

    number, username = _int(chat.get("id")), chat.get("username")
    return (chat.get("type") != "private" or number <= 0 or str(username or "").lower().endswith("bot")
            or any(member.tg_user_id == number for member in get_active_staff())
            or is_private_contact(user_id=number, username=username) or is_private_chat(None, _name(chat)))


def _name(chat) -> str:
    return " ".join(str(chat.get(key) or "") for key in ("first_name", "last_name")).strip()[:120]


def excluded(lead) -> bool:
    """The owner excluded this deal or one of its contacts."""
    from ..privacy_exclusions import is_private_contact

    contacts = (lead.get("_embedded") or {}).get("contacts") or []
    return is_private_contact(lead_id=lead["id"]) or any(
        is_private_contact(contact_id=ref.get("id")) for ref in contacts if isinstance(ref, dict))


async def sellers_lead(db, seller, lead_id):
    """The mirrored deal while it still belongs to this seller, or None."""
    from src.api.rbac import Principal, Role

    from ..parallel import lead_identity, runtime

    lead = await db.get("leads", lead_id) if lead_id else None
    if not lead_identity.current(lead, lead_id) or excluded(lead):
        return None
    scope = runtime.seller_scope(Principal(subject=str(seller), role=Role.SELLER, auth_type="session"))
    return lead if runtime.visible_to(lead, scope) else None


async def _known_client(db, seller, chat):
    """The amoCRM bridge already tied this Telegram person to one open deal of this very seller."""
    from ..tg_amo_bridge.runtime import _store as bridge

    known = await bridge.get_chat_link(chat) or {}
    lead = await sellers_lead(db, seller, known.get("linked_lead_id"))
    contacts = {ref.get("id") for ref in ((lead or {}).get("_embedded") or {}).get("contacts") or []}
    if lead and lead.get("status_id") not in _CLOSED and known.get("linked_contact_id") in contacts:
        return lead["id"]
    return None


async def _message(db, seller, body):
    chat, sender = body.get("chat") or {}, _int((body.get("from") or {}).get("id"))
    number, message = _int(chat.get("id")), _int(body.get("message_id"))
    if message <= 0 or sender not in (seller, number) or _personal(chat):
        return {"handled": False, "reason": "not_a_client"}
    tie = await data.link(db, seller, number)
    if not tie:
        lead_id = await _known_client(db, seller, number)
        if not lead_id:
            _wait(seller, chat)
            return {"handled": False, "reason": "not_linked"}
        await data.set_link(db, seller, number, lead_id, "bridge")
        tie = {"lead": lead_id}
    if not tie["lead"]:  # the seller said this is not a client; only the seller can tie it again
        _wait(seller, chat)
        return {"handled": False, "reason": "refused_by_seller"}
    lead = await sellers_lead(db, seller, tie["lead"])
    if not lead:
        return {"handled": False, "reason": "deal_not_sellers"}
    if lead.get("status_id") in _CLOSED:
        _wait(seller, chat)  # the client is back: the seller may tie the chat to a new deal
    kind = next((name for name in _KINDS if body.get(name)), "text")
    at = _seconds(body.get("date")) or int(time.time())
    await data.add(db, seller, number, message, "team" if sender == seller else "client", kind,
                   str(body.get("text") or body.get("caption") or "")[:10000], at,
                   _seconds(body.get("edit_date")))
    return {"handled": True}


def _wait(seller, chat):
    now, key = time.time(), (seller, _int(chat.get("id")))
    for old in [k for k, row in _waiting.items() if now - row["at"] > _WAIT_SECONDS]:
        del _waiting[old]
    _waiting[key] = {"key": (_waiting.get(key) or {}).get("key") or uuid.uuid4().hex, "name": _name(chat), "at": int(now)}


def waiting(seller) -> list[dict]:
    """Chats only this seller sees, to tie to a deal by hand."""
    now = time.time()
    rows = [row for (who, _), row in _waiting.items() if who == seller and now - row["at"] <= _WAIT_SECONDS]
    return sorted(rows, key=lambda row: row["at"], reverse=True)[:20]


async def tie(db, seller, key, lead_id) -> bool:
    chat = next((c for (who, c), row in _waiting.items() if who == seller and row["key"] == key), None)
    if chat is None:
        return False
    await data.set_link(db, seller, chat, lead_id, str(seller))
    _waiting.pop((seller, chat), None)
    return True
