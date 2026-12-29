"""Opt-in Telegram Saved Messages recovery for scheduled lessons. No video bytes on disk."""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from .inspect_posts import Conflict, matches
from .policy import START, ZONE, Journal, nonce, today
from .telegram import Channel, video_media

_SERIES = f"#OishaPSBackup {START} "


def _normalized(value: str) -> str:
    return " ".join(value.split())


def _marker(row: dict, message: Any) -> str:
    """Bind the Telegram rendition, including transcoded videos, to the approved lesson."""
    video_media(message)
    doc = message.media.document
    if not doc.id or not doc.date or doc.date.tzinfo is None:
        raise Conflict("Incomplete source document")
    # Exclude renewable file references and access credentials. Only carry the public
    # TL metadata digest, the document ID, its size and the original caption.
    digest = hashlib.sha256()
    digest.update(f"{doc.mime_type}/{int(doc.date.timestamp())}/".encode())
    for attr in doc.attributes:
        digest.update(bytes(attr))
    marker = (
        f"{_SERIES}D{row['day']:02d} doc={doc.id} size={doc.size} "
        f"meta={digest.hexdigest()}\n\n{row['caption']}"
    )
    if len(marker.encode("utf-16-le")) > 2048:
        raise Conflict("Backup marker exceeds Telegram caption limit")
    return marker


def _source(row: dict, message: Any) -> str:
    scheduled = message.date.astimezone(ZONE)
    text = _normalized(message.message or "")
    if (scheduled.date().isoformat() != row["date"] or (scheduled.hour, scheduled.minute) != (9, 0)
            or row["tag"] not in text.split() or text != _normalized(row["caption"])):
        raise Conflict("Scheduled video does not match the lesson")
    return _marker(row, message)


def _identity(channel: Channel, row: dict, marker: str) -> int:
    detail = f"archive/{row['video_bytes']}/{row['video_sha256']}/{_normalized(marker)}"
    return nonce(channel.room_id, row["day"], detail)


def _readback(inventory: list, row: dict, source: Any, marker: str) -> int | None:
    prefix = f"{_SERIES}D{row['day']:02d} "
    found = []
    for saved in inventory:
        text = saved.message or ""
        if (text.startswith(prefix) or row["tag"] in text.split()
                or saved.media.document.id == source.media.document.id):
            found.append(saved)
    if not found:
        return None
    saved = found[0]
    if (len(found) != 1 or saved.id <= 0 or _marker(row, saved) != marker
            or _normalized(saved.message) != _normalized(marker)):
        raise Conflict("Unverified or repeated Telegram backup")
    return saved.id


async def _recover_receipts(channel: Channel, journal: Journal, rows: list) -> None:
    """A crash may separate a successful save from recording its message ID."""
    inventory = None
    for row in rows:
        day = row["day"]
        signature = journal.receipt(day, "backup_meta")
        if not signature or journal.receipt(day, "backup"):
            continue
        if inventory is None:
            inventory = await channel.saved_videos()
        prefix = f"{_SERIES}D{day:02d} "
        saved = next((m for m in inventory if (m.message or "").startswith(prefix)), None)
        if not saved:
            continue
        marker = _marker(row, saved)
        if _identity(channel, row, marker) != signature:
            raise Conflict("Saved video does not match verified source")
        saved_id = _readback(inventory, row, saved, marker)
        if saved_id is not None:
            journal.confirm(day, "backup", saved_id)


async def backup_step(
    channel: Channel, journal: Journal, rows: list, pending: list, now: datetime,
) -> int:
    """Recover receipts first, then add at most one new self-chat video per pass."""
    await _recover_receipts(channel, journal, rows)
    archived = journal.archived()
    first = today(now)
    inventory = None
    for row in rows:
        day = row["day"]
        if not first <= day <= 64 or day in archived:
            continue
        sources = matches(pending, row, "video")
        if not sources:
            continue
        if len(sources) != 1:
            raise Conflict("Multiple scheduled copies of a lesson")
        source = sources[0]
        marker = _source(row, source)
        signature = _identity(channel, row, marker)
        if inventory is None:
            inventory = await channel.saved_videos()
        existing = _readback(inventory, row, source, marker)
        journal.confirm(day, "backup_meta", signature)
        if journal.receipt(day, "backup_meta") != signature:
            raise Conflict("Source video changed after initial observation")
        if existing is not None:
            journal.confirm(day, "backup", existing)
            continue
        if not journal.claim(day, "backup", now):
            continue
        await channel.save_video(source, marker, nonce(channel.room_id, day, "backup"))
        saved_id = _readback(await channel.saved_videos(), row, source, marker)
        if saved_id is not None:
            journal.confirm(day, "backup", saved_id)
        break
    return len(journal.archived())


async def restored(channel: Channel, journal: Journal, row: dict):
    """Refresh Telegram's media reference and reject a changed message, marker or file."""
    day = row["day"]
    saved_id = journal.receipt(day, "backup")
    if not saved_id and journal.receipt(day, "backup_meta"):
        await _recover_receipts(channel, journal, [row])
        saved_id = journal.receipt(day, "backup")
        if not saved_id:
            raise FileNotFoundError("Pending recovery message not found")
    if not saved_id:
        raise Conflict("No verified recovery message for lesson")
    message = await channel.saved_video(saved_id)
    marker = _marker(row, message)
    if (message.id != saved_id or _normalized(message.message) != _normalized(marker)
            or _identity(channel, row, marker) != journal.receipt(day, "backup_meta")):
        raise Conflict("Recovery video no longer matches verified source")
    return video_media(message)
