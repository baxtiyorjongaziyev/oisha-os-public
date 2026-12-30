"""Hali kelmagan xodim bilan shaxsiy chatda suhbat boshlaydi; javob boʻlmasa guruhdagi oʻz mavzusida soʻraydi."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional

from src.services.core.attendance import (
    holiday_talk, presence_chat, presence_location, presence_others, presence_plan, presence_talk,
)
from src.time_utils import get_local_now

logger = logging.getLogger("PresenceChat")
CONTEXT_SECONDS = 48 * 3600


async def _recent(telegram_id: int, now: datetime) -> list[str]:
    """Xodimning guruhdagi oxirgi gaplari; topilmasa savol usiz tuziladi."""
    from src.services.core.jamoa_ritm.store import JamoaStore

    try:
        return await JamoaStore().member_texts(
            presence_chat.group_id(), telegram_id, int(now.timestamp()) - CONTEXT_SECONDS)
    except Exception:
        logger.debug("[PRESENCE] suhbat oʻqilmadi", exc_info=True)
        return []


async def _others_today(now: datetime) -> list[str]:
    """Bugun guruhda jamoa aʼzolari yozgan gaplar (Oishaning oʻz xabarlarisiz)."""
    from src.services.core.jamoa_ritm.store import ROLE_MEMBER, JamoaStore

    start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    try:
        rows = await JamoaStore().recent_messages(presence_chat.group_id(), start)
    except Exception:
        logger.debug("[PRESENCE] guruh gaplari oʻqilmadi", exc_info=True)
        return []
    return [r["text"] for r in rows if r.get("role") == ROLE_MEMBER]


async def _owner_in_group(owner_id: int, since: int) -> list[str]:
    """Rahbarning jamoa guruhidagi gaplari: bayram haqida allaqachon aytgan boʻlishi mumkin."""
    from src.services.core.jamoa_ritm.store import JamoaStore

    try:
        return await JamoaStore().member_texts(presence_chat.group_id(), owner_id, since)
    except Exception:
        logger.debug("[HOLIDAY] guruh gaplari oʻqilmadi", exc_info=True)
        return []


async def holiday_tick(db: Any, bot: Any, now: datetime) -> bool:
    """Yaqin bayramni rahbardan aniqlaydi: avval guruhdagi gapini oʻqiydi, topilmasa oʻzidan soʻraydi."""
    from src.handlers.holiday_reply import tell_askers
    from src.services.core.telegram.telegram_ai_features import get_owner_topic_id
    from src.settings import settings

    owner_id = int(getattr(settings, "OWNER_ID", 0) or 0)
    if not owner_id:
        return False
    for talk in await holiday_talk.current(db, now):
        heard = await _owner_in_group(owner_id, holiday_talk.listen_from(talk, now))
        answer = await holiday_talk.from_group(db, talk, heard, now)
        if answer is not None and answer.talk is not None:
            text, talk = answer.reply, answer.talk
        elif holiday_talk.time_to_ask(talk, now):
            text, talk = await holiday_talk.ask(db, talk, now)
        else:
            continue
        sent = await bot.send_message(owner_id, text, parse_mode=None, message_thread_id=get_owner_topic_id("hr"))
        await holiday_talk.sent(db, talk, int(sent.message_id))
        if answer is not None:
            await tell_askers(bot, answer)
        return True
    return False


def _unreachable(exc: Exception) -> bool:
    """Xodim botni ochmagan yoki bloklagan: qayta urinish foydasiz, mavzuga yoziladi."""
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

    return isinstance(exc, TelegramForbiddenError) or (
        isinstance(exc, TelegramBadRequest) and "chat not found" in str(exc).lower())


async def _to_topic(db: Any, bot: Any, person: presence_chat.Person, now: datetime, *, failed_now: bool) -> None:
    """Sotuv guruhidagi faqat shu xodimning mavzusiga, uning ismini belgilab yozadi."""
    from aiogram.types import MessageEntity, User

    day = now.date().isoformat()
    chat = await presence_talk.load(db, day, person.telegram_id)
    text = presence_talk.topic_question(person, now, (await bot.me()).username,
                                        failed_now=failed_now, unreachable=chat.unreachable)
    entities = [MessageEntity(type="text_mention", offset=0, length=len(person.name.encode("utf-16-le")) // 2,
                              user=User(id=person.telegram_id, is_bot=False, first_name=person.name))]
    sent = await bot.send_message(presence_chat.group_id(), text, parse_mode=None, entities=entities,
                                  message_thread_id=presence_talk.TOPICS[person.slug])
    await presence_chat.set_message(db, day, person.telegram_id, int(sent.message_id))


async def _to_private(db: Any, bot: Any, step: presence_plan.Step, now: datetime, **extra: Any) -> None:
    from src.handlers.presence_chat_reply import private_location

    person, follow_up = step.person, step.kind == presence_plan.FOLLOW_UP
    markup = None
    if step.kind == presence_plan.GREET:
        text = await presence_talk.greeting(person, now, await _recent(person.telegram_id, now), **extra)
    else:
        text = presence_talk.question(person, step.status, now, follow_up=follow_up)
        if follow_up:
            location = private_location(
                lead="" if step.status == presence_chat.OFFICE else presence_location.IF_ARRIVED)
            text, markup = f"{text} {location['text']}", location["reply_markup"]
    try:
        sent = await bot.send_message(person.telegram_id, text, parse_mode=None, reply_markup=markup)
    except Exception as exc:
        if not _unreachable(exc):
            raise
        logger.warning("[PRESENCE] %s bilan shaxsiy chat ochilmagan, oʻz mavzusida soʻraladi", person.slug)
        await _to_topic(db, bot, person, now, failed_now=True)
        await presence_talk.mark_unreachable(db, person, now, followed_up=follow_up)
        return
    await presence_talk.said(db, person, text, now, int(sent.message_id), follow_up=follow_up)


async def tick(db: Any, bot: Any, now: datetime, notify_owner: Callable[[str], Awaitable[Any]],
               *, generate: Optional[presence_chat.Generate] = None) -> Optional[str]:
    """Bir qadam: koʻpi bilan bitta savol yoki rahbarga bitta xabar."""
    if await holiday_talk.waiting(db, now.date()):
        return None  # xodim "bugun bayram-ku" degan, rahbarning javobi kutilyapti
    step = await presence_plan.next_step(db, now, presence_chat.staff())
    if step is None:
        return None
    person = step.person
    heard = presence_others.said_about(person, await _others_today(now))
    if heard is not None and heard != step.status:
        # Kimdir guruhda allaqachon aytgan: qayta soʻralmaydi.
        await presence_others.record(db, person, heard, now)
        return heard
    if step.kind == presence_plan.GIVE_UP:
        await presence_chat.give_up(db, now.date().isoformat(), person.telegram_id)
        await notify_owner(f"{person.name}: shaxsiy chatda ham, guruhdagi mavzusida ham soʻradim, javob bermadi. "
                           "Bugun ofisdaligi nomaʼlum.")
        return presence_chat.NO_REPLY
    await presence_chat.claim(db, person, now)
    if step.kind == presence_plan.TOPIC:
        await _to_topic(db, bot, person, now, failed_now=False)
    else:
        await _to_private(db, bot, step, now, **({"generate": generate} if generate else {}))
    return presence_chat.ASKED


async def presence_chat_loop(bot_runtime: Any) -> None:
    from src.database_pool import db_pool
    from src.schedulers.attendance_summary_scheduler import _send
    from src.services.core.attendance import bootstrap
    from src.services.core.attendance.schema import init_attendance_tables

    bot = getattr(bot_runtime, "bot", None)
    if not presence_chat.enabled() or bot is None:
        logger.info("[PRESENCE] Oʻchiq.")
        return

    async def _notify(text: str) -> bool:
        return await asyncio.to_thread(_send, text)

    prepared = False
    await asyncio.sleep(30)
    while True:
        try:
            if not prepared:
                await init_attendance_tables(db_pool)
                await presence_talk.init_table(db_pool)
                linked = await presence_chat.link_staff(db_pool)
                if linked:
                    await bootstrap.run(db_pool)  # shaxsiy ish kunlari
                logger.info("[PRESENCE] tayyor, ulandi: %s", linked)
                prepared = True
            try:
                await holiday_tick(db_pool, bot, get_local_now())
            except Exception:
                logger.error("[HOLIDAY] Bayram kuni aniqlanmadi.", exc_info=True)
            await tick(db_pool, bot, get_local_now(), _notify)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("[PRESENCE] Loop xatosi.", exc_info=True)
        await asyncio.sleep(60)
