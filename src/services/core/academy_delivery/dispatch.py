"""Reconcile Telegram's delivery and scheduling views before claiming a repair."""
from __future__ import annotations

import asyncio
from datetime import datetime

from telethon.errors import FloodWaitError

from .inspect_posts import Conflict, matches
from .policy import ZONE, Journal, allowed, nonce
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

    def _status(self, state, row, kind):
        day = row["day"]
        sent, pending = (matches(messages, row, kind) for messages in state)
        if len(sent) + len(pending) > 1:
            raise Conflict("Multiple matching course records")
        if sent:
            self.journal.confirm(day, kind, sent[0].id)
            return "ok", None
        if self.journal.receipt(day, kind):
            # A manually removed, previously delivered post is not a missed send.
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

    async def _one(self, state, row, kind, takeover):
        status, pending = self._status(state, row, kind)
        if status not in ("missing", "overdue"):
            return status, state
        day = row["day"]
        if not allowed(self.clock(), day, kind, takeover=takeover):
            return "wait", state
        key = nonce(self.channel.room_id, day, kind)
        if pending is None:
            media, title = await self._media(row, kind, key)
        # Uploading can take time. Do not use a stale absence as write permission.
        state = await self.channel.snapshot()
        fresh, current = self._status(state, row, kind)
        if fresh != status or getattr(pending, "id", None) != getattr(current, "id", None):
            return fresh, state
        if kind != "video" and self._status(state, row, "video")[0] != "ok":
            return "blocked", state
        now = self.clock()
        if not allowed(now, day, kind, takeover=takeover):
            return "wait", state
        if not self.journal.claim(day, kind, now):
            return "pending", state
        if pending is not None:
            await self.channel.release(pending.id)
        else:
            await self.channel.post(media, title, key)
        state = await self.channel.snapshot()
        result, _ = self._status(state, row, kind)
        return ("ok" if result == "ok" else "pending"), state

    async def check(self, row, *, takeover=False, initial=None):
        state = initial if initial is not None else await self.channel.snapshot()
        result = []
        for kind in KINDS:
            try:
                if result and result[0] != "ok":
                    status, _ = self._status(state, row, kind)
                    if status in ("missing", "overdue"):
                        status = "blocked"
                else:
                    status, state = await self._one(state, row, kind, takeover)
            except Conflict:
                status = "conflict"
            except FloodWaitError:
                raise
            except Exception:
                if kind != "pdf":
                    raise
                state = await self.channel.snapshot()
                status = "ok" if self._status(state, row, kind)[0] == "ok" else "error"
            result.append(status)
        return tuple(result)
