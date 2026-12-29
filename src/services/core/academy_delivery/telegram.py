"""Telegram transport for one private course, using the existing owner session."""
from __future__ import annotations

import re
from datetime import datetime, time
from typing import Any

from telethon import functions, types, utils

from .policy import START, ZONE

_START = datetime.combine(START, time.min, tzinfo=ZONE)
_MAX_HISTORY = 2048
_MAX_QUEUE = 256
_BACKUP = re.compile(r"(?<!\S)#OishaPSBackup(?!\w)")


def _text(value: str) -> types.TextWithEntities:
    return types.TextWithEntities(text=value, entities=[])


def quiz_media(quiz: dict, nonce: int) -> types.InputMediaPoll:
    """Plan answer numbers start at 1, TL quiz answer indices start at 0."""
    options = quiz["options"]
    answer = quiz["correct_option"]
    if (not isinstance(options, list) or not 2 <= len(options) <= 10
            or type(answer) is not int or not 1 <= answer <= len(options)):
        raise ValueError("Invalid course quiz")
    poll = types.Poll(
        id=nonce, hash=0, question=_text(quiz["question"]),
        answers=[types.InputPollAnswer(text=_text(option)) for option in options],
        quiz=True, public_voters=False, multiple_choice=False,
    )
    solution = quiz.get("explanation") or None
    return types.InputMediaPoll(
        poll=poll, correct_answers=[answer - 1], solution=solution,
        solution_entities=[] if solution else None,
    )


def video_media(message: Any) -> types.InputMediaDocument:
    """Reuse Telegram's fresh reference. Never download or re-upload videos."""
    media = getattr(message, "media", None)
    doc = getattr(media, "document", None)
    if (getattr(message, "noforwards", False) or getattr(media, "ttl_seconds", None)
            or not isinstance(doc, types.Document) or not doc.file_reference
            or not doc.mime_type.startswith("video/") or doc.size <= 0
            or not any(isinstance(a, types.DocumentAttributeVideo)
                       and not a.round_message and a.duration > 0 for a in doc.attributes)):
        raise ValueError("Protected or invalid course video")
    return types.InputMediaDocument(id=utils.get_input_document(doc))


def _check_room(room: Any, room_id: int, title: str) -> None:
    if (not isinstance(room, types.Channel) or utils.get_peer_id(room) != room_id
            or not title or room.title != title or not room.broadcast
            or room.megagroup or room.left or room.username
            or any(name.active for name in room.usernames or [])
            or not (room.creator or getattr(room.admin_rights, "post_messages", False))):
        raise RuntimeError("Private course channel or permissions changed")


def _message_id(message: Any, peer_id: int) -> int:
    peer = getattr(message, "peer_id", None)
    mid = getattr(message, "id", None)
    date = getattr(message, "date", None)
    if (peer is None or utils.get_peer_id(peer) != peer_id or type(mid) is not int or mid <= 0
            or not isinstance(date, datetime) or date.tzinfo is None):
        raise RuntimeError("Incomplete or unrelated Telegram record")
    return mid


def _send(peer, media, caption: str, random_id: int, *, silent: bool = False):
    if type(random_id) is not int or not random_id or not -(1 << 63) <= random_id < 1 << 63:
        raise ValueError("Stable Telegram request ID required")
    return functions.messages.SendMediaRequest(
        peer=peer, media=media, message=caption, random_id=random_id, silent=silent,
    )


class Channel:
    def __init__(self, client: Any, owner_id: int, room_id: int, title: str):
        self.client = client
        self.owner_id = owner_id
        self.room_id = room_id
        self.title = title
        self._peer: types.InputPeerChannel | None = None
        self._protected = True
        self.can_delete = False
        self._published: dict[int, Any] = {}
        self._queue: set[int] = set()
        self._backup_ack: int | None = None

    async def connect(self) -> None:
        """Bind to an already connected user client. Never start a session."""
        self._peer = None
        self.can_delete = False
        self._published.clear()
        self._queue.clear()
        if self.client is None or not self.client.is_connected():
            raise RuntimeError("Owner Telegram session unavailable")
        owner = await self.client.get_me()
        if (not owner or owner.id != self.owner_id or self.owner_id <= 0
                or owner.bot or owner.deleted):
            raise RuntimeError("Wrong Telegram account")
        room = await self.client.get_entity(self.room_id)
        _check_room(room, self.room_id, self.title)
        self.can_delete = bool(room.creator or getattr(room.admin_rights, "delete_messages", False))
        self._protected = bool(room.noforwards)
        self._peer = utils.get_input_peer(room)

    def _ready(self) -> types.InputPeerChannel:
        if self._peer is None or not self.client.is_connected():
            raise RuntimeError("Course channel not connected")
        return self._peer

    async def snapshot(self) -> tuple[list, list]:
        """Queue first, so a scheduled post moving to history never falls between reads."""
        self._queue.clear()
        self._published.clear()
        peer = self._ready()
        response = await self.client(functions.messages.GetScheduledHistoryRequest(peer=peer, hash=0))
        pending = getattr(response, "messages", None)
        if (not isinstance(pending, list) or len(pending) > _MAX_QUEUE
                or getattr(response, "count", len(pending)) != len(pending)
                or getattr(response, "inexact", False)):
            raise RuntimeError("Incomplete Telegram schedule")
        scheduled = {_message_id(item, self.room_id) for item in pending}
        if len(scheduled) != len(pending):
            raise RuntimeError("Duplicate scheduled record")
        delivered = []
        seen = set()
        async for item in self.client.iter_messages(peer, limit=_MAX_HISTORY + 1):
            mid = _message_id(item, self.room_id)
            if item.date < _START:
                break
            if len(delivered) >= _MAX_HISTORY or mid in seen:
                raise RuntimeError("Incomplete Telegram history")
            seen.add(mid)
            delivered.append(item)
        if not delivered:
            raise RuntimeError("Empty Telegram course history")
        self._published = {item.id: item for item in delivered}
        self._queue = scheduled
        return delivered, pending

    async def pdf_content(self, item, size: int) -> bytes:
        self._ready()
        _message_id(item, self.room_id)
        doc = item.media.document
        if (not 0 < size <= 49_000_000 or doc.size != size or doc.mime_type != "application/pdf"):
            raise ValueError("Unexpected PDF")
        data = await self.client.download_media(item, file=bytes)
        if not isinstance(data, bytes) or len(data) != size or not data.startswith(b"%PDF-"):
            raise ValueError("Unverified PDF")
        return data

    async def remove_copy(self, keep, extra) -> None:
        peer = self._ready()
        keep_id = _message_id(keep, self.room_id)
        mid = _message_id(extra, self.room_id)
        if (not self.can_delete or keep_id == mid or getattr(extra, "pinned", False)
                or self._published.get(keep_id) is not keep or self._published.get(mid) is not extra):
            raise RuntimeError("Course duplicate not confirmed")
        self._published.clear()
        await self.client(functions.channels.DeleteMessagesRequest(
            channel=utils.get_input_channel(peer), id=[mid],
        ))

    async def release(self, message_id: int) -> None:
        if message_id not in self._queue:
            raise RuntimeError("Scheduled item not confirmed")
        self._queue.remove(message_id)
        await self.client(functions.messages.SendScheduledMessagesRequest(
            peer=self._ready(), id=[message_id],
        ))

    async def post(self, media, caption: str, random_id: int) -> None:
        if not isinstance(media, (types.InputMediaDocument, types.InputMediaUploadedDocument,
                                  types.InputMediaPoll)):
            raise TypeError("Unsupported course media")
        await self.client(_send(self._ready(), media, caption, random_id))

    async def pdf(self, raw: bytes, name: str) -> types.InputMediaUploadedDocument:
        self._ready()
        if not raw.startswith(b"%PDF-") or not re.fullmatch(r"PS-\d\d\.pdf", name):
            raise ValueError("Invalid course PDF")
        uploaded = await self.client.upload_file(raw, file_name=name)
        return types.InputMediaUploadedDocument(
            file=uploaded, mime_type="application/pdf",
            attributes=[types.DocumentAttributeFilename(file_name=name)],
        )

    async def save_video(self, message, marker: str, random_id: int) -> None:
        self._ready()
        if self._protected:
            raise RuntimeError("Protected course channel")
        _message_id(message, self.room_id)
        if not _BACKUP.search(marker):
            raise ValueError("Missing course backup marker")
        self._backup_ack = None
        reply = await self.client(_send(
            types.InputPeerSelf(), video_media(message), marker, random_id, silent=True,
        ))
        if isinstance(reply, types.UpdateShortSentMessage):
            self._backup_ack = reply.id
        else:
            self._backup_ack = next((
                update.id for update in getattr(reply, "updates", ())
                if isinstance(update, types.UpdateMessageID) and update.random_id == random_id
            ), None)

    def _is_backup(self, item) -> bool:
        if not item or not _BACKUP.search(getattr(item, "message", "") or ""):
            return False
        _message_id(item, self.owner_id)
        return bool(item.out and not item.fwd_from)

    async def saved_videos(self) -> list:
        """Limit self-chat access to tagged results. Never return unrelated messages."""
        self._ready()
        rows = []
        count = 0
        # Telegram indexes the whole hashtag. Bare text can miss existing backups.
        async for item in self.client.iter_messages("me", search="#OishaPSBackup", limit=128):
            count += 1
            if count >= 128:
                raise RuntimeError("Potentially truncated course backup list")
            if self._is_backup(item):
                video_media(item)
                rows.append(item)
        # Search indexing can lag. Read only our own acknowledged ID, then let
        # the archive verifier check the exact marker, rendition and document.
        ack = self._backup_ack
        if ack and not any(item.id == ack for item in rows):
            rows.append(await self.saved_video(ack))
        self._backup_ack = None
        return rows

    async def saved_video(self, message_id: int):
        self._ready()
        item = await self.client.get_messages("me", ids=message_id)
        if item is None:
            raise FileNotFoundError("Recovery source not found")
        if not self._is_backup(item) or item.id != message_id:
            raise RuntimeError("Missing or untrusted course backup")
        video_media(item)
        return item
