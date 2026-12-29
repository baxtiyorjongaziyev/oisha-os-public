"""Reconcile Telegram's delivery and scheduling views before claiming a repair."""
from __future__ import annotations

import asyncio
from datetime import datetime

from telethon.errors import FloodWaitError

from .inspect_posts import Conflict, matches
from .policy import AUDIT_MINUTE, ZONE, Journal, allowed, minute, nonce
from .telegram import quiz_media, video_media

KINDS = ("video", "pdf", "quiz")


def _clock():
    return datetime.now(ZONE)


class Delivery:
    def __init__(self, channel, drive, journal: Journal, *, clock=_clock, use_archive=False,
                 video_cache=None):
        self.channel = channel
        self.drive = drive
        self.journal = journal
        self.clock = clock
        self.use_archive = use_archive
        self.video_cache = {} if video_cache is None else video_cache

    def _status(self, state, row, kind, repair=False):
        day = row["day"]
        sent, pending = (matches(messages, row, kind) for messages in state)
        if len(sent) + len(pending) > 1:
            raise Conflict("Multiple matching course records")
        if sent:
            self.journal.confirm(day, kind, sent[0].id)
            if repair:
                self.journal.reconcile(day, kind, sent[0].id)
            return "ok", None
        old = self.journal.receipt(day, kind)
        if old and (not repair or any(item.id == old for item in state[0])):
            # A still-present, edited post must never authorize a second upload.
            return "removed", None
        if pending:
            item = pending[0]
            if item.date >= self.clock():
                return "scheduled", item
            return "overdue", item
        return "missing", None

    async def _media(self, row, kind, key):
        day = row["day"]
        if kind == "quiz":
            return quiz_media(row["quiz"], key), ""
        if kind == "pdf":
            data = await asyncio.to_thread(self.drive.pdf, row)
            file = await self.channel.pdf(data, f"PS-{day:02d}.pdf")
            return file, row["pdf_caption"]
        if self.use_archive and self.journal.receipt(day, "backup_meta"):
            from .archive import restored
            try:
                return await restored(self.channel, self.journal, row), row["caption"]
            except FileNotFoundError:
                if day not in self.video_cache:
                    raise
        if day in self.video_cache:
            return video_media(self.video_cache[day]), row["caption"]
        raise Conflict("Video source unavailable")

    async def _one(self, state, row, kind, takeover, repair):
        status, pending = self._status(state, row, kind, repair)
        if status not in ("missing", "overdue"):
            return status, state
        day = row["day"]
        if not allowed(self.clock(), day, kind, takeover=takeover):
            return "wait", state
        old = self.journal.receipt(day, kind)
        part = f"{kind}/replace/{old}" if old else kind
        key = nonce(self.channel.room_id, day, part)
        if pending is None:
            media, title = await self._media(row, kind, key)
        # Uploading can take time. Do not use a stale absence as write permission.
        state = await self.channel.snapshot()
        fresh, current = self._status(state, row, kind, repair)
        if fresh != status or getattr(pending, "id", None) != getattr(current, "id", None):
            return fresh, state
        if not repair and kind != "video" and self._status(state, row, "video")[0] != "ok":
            return "blocked", state
        now = self.clock()
        if not allowed(now, day, kind, takeover=takeover):
            return "wait", state
        if repair and not AUDIT_MINUTE <= minute(now, day) < 1440:
            return "wait", state
        if not self.journal.claim(day, part, now, retry=120 if repair else 900):
            return "pending", state
        if pending is not None:
            await self.channel.release(pending.id)
        else:
            await self.channel.post(media, title, key)
        state = await self.channel.snapshot()
        result, _ = self._status(state, row, kind, repair)
        return ("ok" if result == "ok" else "pending"), state

    async def check(self, row, *, takeover=False, initial=None, repair=False):
        state = initial if initial is not None else await self.channel.snapshot()
        repair = repair and takeover and AUDIT_MINUTE <= minute(self.clock(), row["day"]) < 1440
        result = []
        for kind in KINDS:
            try:
                if not repair and result and result[0] != "ok":
                    status, _ = self._status(state, row, kind)
                    if status in ("missing", "overdue"):
                        status = "blocked"
                else:
                    status, state = await self._one(state, row, kind, takeover, repair)
            except Conflict:
                status = "conflict"
            except FloodWaitError:
                raise
            except Exception:
                if kind != "pdf" and not repair:
                    raise
                state = await self.channel.snapshot()
                status = "ok" if self._status(state, row, kind, repair)[0] == "ok" else "error"
            result.append(status)
        return tuple(result)
