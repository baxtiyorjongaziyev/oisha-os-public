"""Client chats of one deal, read live from amoCRM. Nothing is stored or logged here.

amoCRM itself says which deal a chat belongs to (``/api/v4/talks``). A chat that points
to another deal as well, or to none, is never shown: a seller could read a stranger's words.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from ..privacy_exclusions import is_private_chat, is_private_contact
from .remote import RemoteUnavailable

PAGE = 50
MAX_CHATS = 5
MAX_PAGE = 40
_TALKS = 250
_CHAT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_OWN_CHANNEL = "amo.ext."  # Oishaning oʻz Telegram kanali
_KINDS = {"picture": "Rasm", "voice": "Ovozli xabar", "audio": "Audio", "video": "Video", "file": "Fayl",
          "sticker": "Stiker", "location": "Joylashuv", "contact": "Kontakt"}
NO_PERMISSION = "yozishmasini oʻqishga amoCRM hali ruxsat bermagan. Hozircha uni amoCRMʼda oching."
UNREADABLE = "yozishmasini hozir oʻqib boʻlmadi. Keyinroq qayta oching."


class ChatsUnavailable(RuntimeError):
    pass


class NoPermission(ChatsUnavailable):
    """The amoCRM integration has no "external chat history" scope."""


@dataclass(frozen=True)
class Dialog:
    chat: str
    contact: int
    lead: int
    origin: str
    talks: tuple[int, ...]  # newest first

    @property
    def own(self) -> bool:
        return self.origin.startswith(_OWN_CHANNEL)

    @property
    def channel(self) -> str:
        from ...instagram.direct_sources import instagram

        if self.own or self.origin == "telegram":
            return "Telegram"
        if instagram(self.origin):
            return "Instagram"
        if "whatsapp" in self.origin or "wazzup" in self.origin or self.origin == "waba":
            return "WhatsApp"
        return "Boshqa kanal"


def _positive(value) -> bool:
    return type(value) is int and value > 0


def _group(rows, contacts, lead_id):
    """(certain dialogs, number of chats that touch this deal or contact without a certain link)."""
    chats: dict[str, list] = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("contact_id") not in contacts
                or not _positive(row.get("talk_id")) or not _CHAT_ID.fullmatch(str(row.get("chat_id") or ""))):
            raise ChatsUnavailable("Unexpected talk")  # a filter that leaks rows proves nothing
        chats.setdefault(row["chat_id"], []).append(row)
    found, unclear = [], 0
    for chat, talks in chats.items():
        linked = {(row.get("entity_type"), row["entity_id"]) for row in talks if row.get("entity_id") is not None}
        if linked and ("lead", lead_id) not in linked:
            continue  # another deal of the same client
        people = {row["contact_id"] for row in talks}
        origins = {str(row.get("origin") or "") for row in talks}
        if linked != {("lead", lead_id)} or len(people) != 1 or len(origins) != 1:
            unclear += 1
            continue
        talks = sorted(talks, key=lambda row: row.get("updated_at") or 0, reverse=True)
        found.append((talks[0].get("updated_at") or 0, Dialog(
            chat, people.pop(), lead_id, origins.pop(),
            tuple(row["talk_id"] for row in talks if row.get("entity_id") == lead_id))))
    found.sort(key=lambda item: item[0], reverse=True)
    return [dialog for _, dialog in found], unclear


async def linked(remote, lead) -> tuple[list[Dialog], int]:
    lead_id = lead["id"]
    refs = (lead.get("_embedded") or {}).get("contacts") or []
    contacts = {ref["id"] for ref in refs if isinstance(ref, dict) and _positive(ref.get("id"))}
    if not contacts or is_private_contact(lead_id=lead_id):
        return [], 0
    contacts = {cid for cid in contacts if not is_private_contact(contact_id=cid)}
    if not contacts:
        return [], 0
    data = await remote.request("get", "/api/v4/talks",
                                params={"filter[contact_id][]": sorted(contacts), "limit": _TALKS})
    rows = (data.get("_embedded") or {}).get("talks", [])
    if not isinstance(rows, list) or len(rows) >= _TALKS:
        raise ChatsUnavailable("Incomplete talks")
    dialogs, unclear = _group(rows, contacts, lead_id)
    return [d for d in dialogs if not is_private_chat(d.chat, None)], unclear


def _message(uid, at, client, kind, text):
    kind = str(kind or "text")
    label = _KINDS.get(kind, "" if kind == "text" else "Xabar")
    text = str(text or "").strip()[:10000]
    return {"id": str(uid), "at": at, "side": "client" if client else "team", "text": text or label or "Xabar",
            "file": label if text else ""}


async def _own_messages(amojo, dialog, page):
    rows = await amojo.history(dialog.chat, offset=(page - 1) * PAGE, limit=PAGE) if amojo else None
    if rows is None:
        raise ChatsUnavailable("amoJo history")
    peers, result = set(), []
    for row in reversed(rows):  # amoJo gives the newest first; messages of one second keep their order
        client = not row.get("receiver")
        person = row["sender"] if client else row["receiver"]
        peers.add(str(person.get("client_id") or ""))
        if (is_private_contact(user_id=person.get("client_id"), phone=person.get("phone"))
                or is_private_chat(None, person.get("name"))):
            return [], False, ""
        body = row["message"]
        result.append(_message(body["id"], row["timestamp"], client, body.get("type"), body.get("text")))
    if len(peers) > 1:
        raise ChatsUnavailable("Several clients in one chat")
    return result, len(rows) == PAGE, next(iter(peers), "")


async def peer(amojo, dialog) -> tuple[int, str]:
    """(Telegram id of the client, id of the newest message), or an error when either is uncertain."""
    messages, _, person = await _own_messages(amojo, dialog, 1)
    if not messages or not (person.isascii() and person.isdigit()) or int(person) <= 0:
        raise ChatsUnavailable("No certain recipient")
    return int(person), sorted(messages, key=lambda m: m["at"])[-1]["id"]


async def _talk_messages(remote, dialog, page):
    result, more = [], False
    for talk in dialog.talks[:3]:
        try:
            data = await remote.request("get", f"/api/v4/talks/{talk}/messages", params={"page": page, "limit": PAGE})
        except RemoteUnavailable as exc:
            if str(exc) == "amocrm_http_403":
                raise NoPermission from exc
            raise
        rows = (data.get("_embedded") or {}).get("messages", [])
        if not isinstance(rows, list):
            raise ChatsUnavailable("Unexpected messages")
        for row in rows:
            if row.get("chat_id") != dialog.chat:
                raise ChatsUnavailable("Message of another chat")
            client = row["type"] == "incoming"
            if is_private_chat(None, ((row.get("author") if client else row.get("recipient")) or {}).get("name")):
                return [], False, ""
            result.append(_message(row["id"], row["created_at"], client, row.get("message_type"), row.get("text")))
        more = more or len(rows) == PAGE
    return result, more, ""


async def read(remote, amojo, dialog, page=1) -> dict:
    """One dialog for the card, oldest message first. A channel that cannot be read says why."""
    card = {"id": dialog.chat, "channel": dialog.channel, "messages": [], "more": False, "problem": ""}
    try:
        messages, card["more"], _ = await (
            _own_messages(amojo, dialog, page) if dialog.own else _talk_messages(remote, dialog, page))
        card["messages"] = sorted({m["id"]: m for m in messages}.values(), key=lambda m: m["at"])
    except NoPermission:
        card["problem"] = f"{dialog.channel} {NO_PERMISSION}"
    except (ChatsUnavailable, RemoteUnavailable, AttributeError, KeyError, TypeError, ValueError):
        card["problem"] = f"{dialog.channel} {UNREADABLE}"
    return card


async def read_all(remote, amojo, dialogs) -> list[dict]:
    return list(await asyncio.gather(*(read(remote, amojo, dialog) for dialog in dialogs[:MAX_CHATS])))
