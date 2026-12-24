"""Nusxa yangilanmay qolsa egasiga darhol Telegram xabari.

Kunlik hisobot xatoni ertalab koʻrsatadi; bu qism esa nusxa
``OISHA_CRM_PARALLEL_STALE_SEC`` (standart 3600 s) dan koʻp yangilanmasa,
bitta ogohlantirish yuboradi va tiklanganda bitta "tiklandi" xabarini yuboradi.
Tungi tinch soatlarda (23:00–07:00) xabar ertalabgacha kutadi.
"""
from __future__ import annotations

import html
import logging
import os
import time

from src.time_utils import is_quiet_hours

logger = logging.getLogger("ParallelCRMWatch")

ALIVE_STATES = {"ready", "partial"}


def stale_seconds() -> int:
    try:
        value = int(os.environ.get("OISHA_CRM_PARALLEL_STALE_SEC", "3600"))
    except ValueError:
        value = 3600
    return max(900, min(value, 86400))


def _when(ts: int) -> str:
    t = time.gmtime(int(ts) + 5 * 3600)
    return f"{t.tm_mday:02d}.{t.tm_mon:02d}, {t.tm_hour:02d}:{t.tm_min:02d}"


async def send_owner(text: str) -> bool:
    from src.settings import settings
    chat = os.environ.get("CRM_MIRROR_REPORT_CHAT_ID") or getattr(settings, "OWNER_ID", None)
    token = os.environ.get("BOT_TOKEN") or getattr(settings, "BOT_TOKEN", None)
    if hasattr(token, "get_secret_value"):
        token = token.get_secret_value()
    if not chat or not token:
        logger.warning("CRM watch: OWNER_ID yoki BOT_TOKEN yoʻq, xabar yuborilmadi")
        return False
    from telegram import Bot
    await Bot(token=token).send_message(chat_id=chat, text=text[:4000],
                                        parse_mode="HTML", disable_web_page_preview=True)
    return True


def _alert_text(last_alive: int | None, sync: dict, link: str | None) -> str:
    lines = ["⚠️ Oisha CRM nusxasi yangilanmayapti"]
    if last_alive:
        lines.append(f"Oxirgi yangilanish: {_when(last_alive)}")
    else:
        lines.append("Nusxa hali bir marta ham yangilanmagan.")
    if sync.get("state") == "unavailable":
        lines.append("Sinxronlash tugamadi.")
    lines.append("amoCRM asosiy tizim, sotuvchilar ishini davom ettiraveradi.")
    if link:
        lines.append(f'<a href="{html.escape(link)}">amoCRM ni ochish</a>')
    return "\n".join(lines)


def _recovered_text(last_alive: int) -> str:
    return ("✅ Oisha CRM nusxasi yana yangilanyapti\n"
            f"Oxirgi yangilanish: {_when(last_alive)}")


async def check(store, *, clock=time.time, sender=send_owner, quiet=is_quiet_hours) -> str:
    """Bitta tekshiruv. Qaytaradi: "ok", "alerted", "recovered", "waiting"."""
    now = int(clock())
    sync = await store.meta("sync") or {}
    if sync.get("state") in ALIVE_STATES and sync.get("checked_at"):
        await store.set_meta("last_alive", int(sync["checked_at"]))
    last_alive = await store.meta("last_alive")
    started = await store.meta("watch_started")
    if started is None:
        started = now
        await store.set_meta("watch_started", now)
    alerted = await store.meta("stale_alerted_at")
    stale = now - int(last_alive if last_alive is not None else started) > stale_seconds()

    if stale and not alerted:
        if quiet():
            return "waiting"
        account = await store.meta("account") or {}
        if await sender(_alert_text(last_alive, sync, account.get("source_url"))):
            await store.set_meta("stale_alerted_at", now)
            return "alerted"
        return "waiting"
    if not stale and alerted:
        if quiet():
            return "waiting"
        if await sender(_recovered_text(int(last_alive))):
            await store.set_meta("stale_alerted_at", None)
            return "recovered"
        return "waiting"
    return "ok"
