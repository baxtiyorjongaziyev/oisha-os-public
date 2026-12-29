"""Independent course delivery watchdog. No extra Telegram login or local media."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime
from pathlib import Path

from src.services.core.academy_delivery.audit import audit_day
from src.services.core.academy_delivery.dispatch import Delivery
from src.services.core.academy_delivery.inspect_posts import matches
from src.services.core.academy_delivery.materials import Drive
from src.services.core.academy_delivery.policy import (
    AUDIT_MINUTE,
    HANDOFF_MINUTE,
    ZONE,
    Journal,
    minute,
    today,
)
from src.services.core.academy_delivery.repair import notify, reconcile
from src.services.core.academy_delivery.telegram import Channel, video_media

log = logging.getLogger("AcademyWatch")
ROOT = Path("data/academy_delivery")
CONFIG = ROOT / "series.json"
HANDOFF_MODE = "handoff_1025"


def interval(now: datetime) -> int:
    """A final overnight check belongs to lesson 64, never to another course."""
    clock = now.astimezone(ZONE)
    day, mm = today(clock), clock.hour * 60 + clock.minute
    if day > 65 or (day == 65 and mm >= 540):
        return 0
    if 500 <= mm < 540:
        return 60
    if mm < 40 or 540 <= mm <= 645:
        return 90
    boundary = next(b for b in (500, 1440) if b > mm)
    return min(1800, (boundary - mm) * 60 - clock.second)


def wake_delay(started: datetime, finished: datetime, delay: float) -> float:
    """Wake for both the recovery and the independent publication check."""
    local = started.astimezone(ZONE)
    for target in (HANDOFF_MINUTE, AUDIT_MINUTE):
        hour, minute = divmod(target, 60)
        boundary = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if local < boundary:
            return min(delay, max(0, (boundary - finished).total_seconds()))
    return delay


def _cache_following_video(job, rows, pending, day):
    # Only an in-memory Telegram object. No downloaded video or session material.
    for key in list(job.video_cache):
        if key < day:
            del job.video_cache[key]
    for row in rows[day - 1:day + 1]:
        try:
            candidates = matches(pending, row, "video")
            if len(candidates) != 1:
                continue
            item = candidates[0]
            if (item.date.astimezone(ZONE).date().isoformat() != row["date"]
                    or item.message.split() != row["caption"].split()):
                continue
            video_media(item)
            job.video_cache[row["day"]] = item
        except (ValueError, AttributeError, KeyError):
            continue


async def cycle(job, rows, config, *, bot_runtime=None):
    now = job.clock()
    day = today(now) - int(now.astimezone(ZONE).hour < 9)
    if not 1 <= day <= 64:
        return 0
    await job.channel.connect()
    if config.get("auto_repair") is True and config.get("mode") == HANDOFF_MODE:
        log.info("[ACADEMY] automatic repair enabled, delete permission=%s", getattr(job.channel, "can_delete", False))
    state = await job.channel.snapshot()
    observed = job.clock()
    if minute(now, day) < AUDIT_MINUTE <= minute(observed, day):
        # Discard a pre-boundary read. The repair below could otherwise mask a gap.
        state = await job.channel.snapshot()
    row = rows[day - 1]
    _cache_following_video(job, rows, state[1], day)
    takeover = config.get("mode") == HANDOFF_MODE
    repair = takeover and config.get("auto_repair") is True
    if repair and AUDIT_MINUTE <= minute(observed, day) < 1440:
        result = await reconcile(job, row, state, observed, bot_runtime)
    else:
        if repair:
            await notify(job, row, observed, bot_runtime)
        await audit_day(job, row, state[0], observed, bot_runtime)
        result = await job.check(row, initial=state, takeover=takeover)
    report = log.info if set(result) <= {"ok", "wait", "scheduled"} else log.warning
    report("[ACADEMY] day=%02d video=%s pdf=%s quiz=%s queued=%d",
           day, *result, len(state[1]))
    if config["archive"]:
        from src.services.core.academy_delivery.archive import backup_step
        count = await backup_step(job.channel, job.journal, rows, state[1], job.clock())
        log.info("[ACADEMY] verified archive receipts=%d", count)
        if count < config["target"] and any(
                r["day"] >= today(now) and r["day"] not in job.journal.archived()
                and matches(state[1], r, "video") for r in rows):
            return 18
    return 0


def _settings():
    if CONFIG.is_symlink() or CONFIG.stat().st_mode & 0o077:
        raise ValueError("Private course settings required")
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if (type(cfg.get("channel")) is not int or cfg["channel"] >= 0
            or not cfg.get("title") or type(cfg.get("archive")) is not bool
            or cfg.get("mode") not in ("overnight", HANDOFF_MODE) or len(cfg["videos"]) != 64
            or (cfg["archive"] and not 1 <= cfg.get("target", 0) <= 64)):
        raise ValueError("Unexpected course configuration")
    return cfg


async def run_once(client, owner, current, *, bot_runtime=None):
    cfg = _settings()
    version = CONFIG.stat().st_mtime_ns
    # A hash-pinned course is immutable. Midnight must not introduce a new
    # dependency on Drive for video checks or quiz recovery during an outage.
    if current.get("version") != version:
        drive = Drive(cfg)
        lessons = await asyncio.to_thread(drive.lessons)
        current.update(version=version, drive=drive, rows=lessons, videos={})
        log.info("[ACADEMY] Drive plan verified, lessons=%d", len(lessons))
    channel = Channel(client, owner, cfg["channel"], cfg["title"])
    with Journal(ROOT / "ledger.sqlite") as journal:
        job = Delivery(channel, current["drive"], journal, use_archive=cfg["archive"],
                       video_cache=current["videos"])
        return await cycle(job, current["rows"], cfg, bot_runtime=bot_runtime)


async def academy_watch_loop():
    from telethon.errors import FloodWaitError

    from src.context import app_ctx
    from src.settings import settings

    started = datetime.now(ZONE)
    await asyncio.sleep(wake_delay(started, started, 20))
    if not CONFIG.is_file():
        return
    if os.name != "posix":
        return
    import fcntl

    state = {}
    with (ROOT / "watch.lock").open("a") as lock:
        while CONFIG.is_file():
            started = datetime.now(ZONE)
            delay = interval(started)
            if not delay:
                return
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    faster = await run_once(app_ctx.client, settings.OWNER_ID, state,
                                            bot_runtime=app_ctx.bot_runtime)
                    if faster:
                        delay = min(faster, delay)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
            except FloodWaitError as exc:
                delay = max(60, int(exc.seconds) + 2)
                log.warning("[ACADEMY] Telegram cooldown=%ds", delay)
                await asyncio.sleep(delay)
                continue
            except Exception as exc:  # noqa: BLE001 - isolate the loop and redact upstream errors
                delay = min(delay, 120)
                log.error("[ACADEMY] deferred: %s", type(exc).__name__)
            await asyncio.sleep(wake_delay(started, datetime.now(ZONE), delay))
