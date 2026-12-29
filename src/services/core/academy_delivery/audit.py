"""Keep one delivery snapshot per lesson and privately notify the verified owner."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from telethon.errors import FloodWaitError

from .dispatch import KINDS
from .inspect_posts import Conflict, matches
from .policy import AUDIT_MINUTE, ZONE, minute

log = logging.getLogger("AcademyWatch")
_LABEL = {"video": "Video", "pdf": "PDF", "quiz": "Test"}
_RETRY_SECONDS = 120


def _inspect(history, row, kind):
    # An edited or incomplete item must not hide other confirmed duplicates.
    found, uncertain = {}, set()
    for item in history:
        try:
            if matches([item], row, kind):
                found[item.id] = item.date.astimezone(ZONE)
        except Conflict:
            uncertain.add(item.id)
    return found, sorted(uncertain)


def report(history, row, room: int, checked: datetime) -> str:
    """Only count published messages. Scheduled messages have their own ID space."""
    prefix = f"https://t.me/c/{-room - 10**12}/"
    # A slow recovery can finish after 10:30 but before the next snapshot.
    deadline = datetime.fromisoformat(row["date"]).replace(tzinfo=ZONE) + timedelta(minutes=AUDIT_MINUTE)
    lines = []
    for kind in KINDS:
        posts, uncertain = _inspect(history, row, kind)
        ids = sorted(posts)
        label = _LABEL[kind]
        if len(ids) > 1:
            lines.append(f"{label} {len(ids)} marta chiqdi.")
            lines.extend(prefix + str(mid) for mid in ids[:5])
        elif ids and posts[ids[0]] > deadline:
            lines.append(f"{label} kechikib, {posts[ids[0]]:%H:%M:%S} da chiqdi.")
            lines.append(prefix + str(ids[0]))
        elif not ids and uncertain:
            lines.append(f"{label} uchun mos postni tasdiqlab boʻlmadi.")
            lines.append(prefix + str(uncertain[0]))
        elif not ids:
            lines.append(f"{label} chiqmadi.")
    if not lines:
        return ""
    local = checked.astimezone(ZONE)
    title = f"Academy · Pro Sotuvchi · {row['tag']}"
    return "\n".join([title, f"{local:%d.%m.%Y, %H:%M} (Toshkent)", "", *lines])


def _record(db, day, now, row, room, history):
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily_audit("
        "day INTEGER PRIMARY KEY, checked INTEGER NOT NULL, notice TEXT NOT NULL,"
        "tried INTEGER, notified INTEGER)"
    )
    query = "SELECT notice, tried, notified FROM daily_audit WHERE day=?"
    saved = db.execute(query, (day,)).fetchone()
    if saved is None and minute(now, day) < 1440:
        body = report(history, row, room, now)
        inserted = db.execute(
            "INSERT OR IGNORE INTO daily_audit(day,checked,notice) VALUES(?,?,?)",
            (day, int(now.timestamp()), body),
        )
        if inserted.rowcount:
            log.info("[ACADEMY] daily audit day=%02d issue=%s", day, bool(body))
        saved = db.execute(query, (day,)).fetchone()
    return saved


async def _previous(channel, runtime, tag, body):
    # A timeout can happen after delivery. Search only this bot's owner dialog.
    if runtime.backend == "aiogram":
        bot_id = runtime.bot.id
    else:
        identity = await runtime.client.get_me()
        if not identity.bot:
            raise ValueError("Expected a bot account")
        bot_id = identity.id
    if type(bot_id) is not int or bot_id <= 0:
        raise ValueError("Invalid bot identity")
    async for message in channel.client.iter_messages(bot_id, limit=100, search=tag):
        if message.sender_id == bot_id and message.raw_text == body:
            return message.id
    return None


async def _notify(runtime, channel, row, db, now, saved):
    owner = channel.owner_id
    if runtime is None or type(owner) is not int or owner <= 0:
        return
    day, stamp = row["day"], int(now.timestamp())
    body, tried, _ = saved
    claimed = db.execute(
        "UPDATE daily_audit SET tried=? WHERE day=? AND notified IS NULL "
        "AND (tried IS NULL OR tried <= ?)",
        (stamp, day, stamp - _RETRY_SECONDS),
    )
    if not claimed.rowcount:
        return
    mid = await send_verified(runtime, channel, row["tag"], body, tried)
    db.execute("UPDATE daily_audit SET notified=? WHERE day=? AND notified IS NULL", (mid, day))
    log.info("[ACADEMY] owner alert confirmed day=%02d", day)


async def send_verified(runtime, channel, tag, body, tried):
    owner = channel.owner_id
    if type(owner) is not int or owner <= 0:
        raise ValueError("Invalid owner")
    mid = None
    if tried is not None:
        mid = await _previous(channel, runtime, tag, body)
    if mid is None:
        sent = await runtime.send_message(owner, body, disable_web_page_preview=True)
        if sent.chat_id != owner:
            raise ValueError("Unexpected alert recipient")
        mid = sent.message_id
    if type(mid) is not int or mid <= 0:
        raise ValueError("Unconfirmed alert")
    return mid


async def audit_day(job, row, history, now: datetime, runtime) -> None:
    """Check before another repair can hide a gap. Retry the original notice only."""
    day = row["day"]
    if not history or not 1 <= day <= 64 or not AUDIT_MINUTE <= minute(now, day) < 1440 + 540:
        return
    try:
        db = job.journal.db
        saved = _record(db, day, now, row, job.channel.room_id, history)
        if saved and saved[0] and saved[2] is None:
            await asyncio.wait_for(_notify(runtime, job.channel, row, db, now, saved), timeout=12)
    except FloodWaitError:
        raise
    except Exception as exc:  # noqa: BLE001 - the bot must not stop channel recovery
        log.warning("[ACADEMY] audit deferred day=%02d reason=%s", day, type(exc).__name__)
