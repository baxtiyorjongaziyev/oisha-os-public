"""Oishaning davomat savoliga shaxsiy chatdagi va guruhdagi javob. Boshqa xabarlar keyingi handlerlarga oʻtadi."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Optional

from src.services.core.attendance import holiday_talk, presence_chat, presence_location, presence_others, presence_talk
from src.time_utils import get_local_now

logger = logging.getLogger(__name__)


async def location_button(bot: Any) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    username = (await bot.me()).username
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📍 Oishaga lokatsiya yuborish", url=f"https://t.me/{username}")]])


_SPEECH = ("voice", "audio", "video_note")
_PICTURE = ("photo", "video")
_PRIVATE_FACE = "Davomatga yozib qoʻyishim uchun /keldim yozing."
# Ketma-ket yozilgan gaplar navbat bilan tushuniladi: ikkalasiga birdan savol qaytmaydi.
_turns: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _see_and_hear(message: Any) -> str:
    """Ovoz, dumaloq video, rasm va videoni matnga oʻgiradi. Oʻqilmasa boʻsh matn."""
    from src.services.core.business_reply import media

    class _Files:
        token = message.bot.token
        base_url = "https://api.telegram.org"

        @staticmethod
        async def call(_method: str, params: dict) -> dict:
            return (await message.bot.get_file(params["file_id"])).model_dump(exclude_none=True)

    return await media.read(message.model_dump(include={*_SPEECH, *_PICTURE}, exclude_none=True), _Files)


def _real_reply(message: Any) -> Any:
    # Forum mavzusidagi oddiy xabarda reply mavzu boshiga ishora qiladi, bu haqiqiy javob emas.
    reply = getattr(message, "reply_to_message", None)
    return None if reply is not None and getattr(reply, "forum_topic_created", None) else reply


async def media_answer(message: Any, db: Any) -> str:
    """Savol kutayotgan xodim rasm/ovoz bilan javob bersa, uning matni. Aks holda boʻsh.

    Faqat bugun savol berilgan va hali javobi yoʻq xodimning fayli ochiladi."""
    user = getattr(message, "from_user", None)
    if (not presence_chat.enabled() or user is None or user.is_bot or getattr(message, "text", None)
            or message.chat.id != presence_chat.group_id()):
        return ""
    heard = any(getattr(message, k, None) for k in _SPEECH)
    if not heard and not any(getattr(message, k, None) for k in _PICTURE):
        return ""
    now, uid, reply = get_local_now(), int(user.id), _real_reply(message)
    try:
        if not await presence_chat.awaiting(
                db, telegram_id=uid, reply_to=None if reply is None else int(reply.message_id), now=now):
            return ""
        caption = getattr(message, "caption", None) or ""
        text = f"{caption}\n{await _see_and_hear(message)}".strip()
        if not text:
            return ""
        person = next((p for p in presence_chat.staff() if p.telegram_id == uid), None)
        status, _ = await presence_chat.understand(
            person.name if person else "Xodim", "Ofisdamisiz?", text, rules=heard)
        # Davomatga aloqasi yoʻq fayl (mijoz hujjati) boshqa handlerlarga oʻtadi.
        return "" if status == presence_chat.UNCLEAR else text
    except Exception:
        logger.error("[PRESENCE] Rasm/ovoz oʻqilmadi.", exc_info=True)
        return ""


def private_person(message: Any) -> Optional[presence_chat.Person]:
    """Shaxsiy chatda oʻzi yozgan (forward emas, buyruq emas) xodim."""
    user, text = getattr(message, "from_user", None), getattr(message, "text", None) or ""
    if (not presence_chat.enabled() or user is None or user.is_bot or getattr(message.chat, "type", "") != "private"
            or text.startswith("/") or getattr(message, "forward_origin", None)
            or not (text or any(getattr(message, k, None) for k in _SPEECH))):
        return None
    try:
        return next((p for p in presence_chat.staff() if p.telegram_id == int(user.id)), None)
    except Exception:
        logger.error("[PRESENCE] Shaxsiy filtrda xato.", exc_info=True)
        return None


def private_location(status: Optional[str] = presence_chat.OFFICE, lead: str = "") -> dict[str, Any]:
    """Jonli lokatsiya soʻrovi. Ofisdagi xodimga bir bosishda yuboradigan tugma ham chiqadi."""
    from src.services.core.attendance import face_verify
    from src.services.core.dispatcher.handlers_attendance import _location_keyboard

    if status is None:
        return {"text": "", "reply_markup": None}
    if face_verify.required():
        return {"text": _PRIVATE_FACE if status == presence_chat.OFFICE else "", "reply_markup": None}
    if status == presence_chat.ON_WAY:
        return {"text": presence_location.ON_THE_WAY, "reply_markup": None}
    return {"text": presence_location.at_office(lead), "reply_markup": _location_keyboard()}


async def handle_private_answer(message: Any, person: presence_chat.Person, db: Any) -> bool:
    """Davomat suhbatini davom ettiradi. False — gap bu suhbatga tegishli emas, keyingi handler oladi."""
    async with _turns[person.telegram_id]:
        try:
            text = getattr(message, "text", None) or ""
            if not text:
                if not await presence_talk.expects_voice(db, person.telegram_id, get_local_now()):
                    return False
                text = await _see_and_hear(message)
            about_day = await holiday_talk.staff_says(db, person, text, get_local_now()) if text else None
            if about_day:
                await message.answer(about_day, parse_mode=None)
                return True
            reply_msg = _real_reply(message)
            turn = await presence_talk.listen(
                db, person, text, get_local_now(), sent_at=getattr(message, "date", None),
                reply_to=None if reply_msg is None else int(reply_msg.message_id)) if text else None
        except Exception:
            logger.error("[PRESENCE] Shaxsiy javob tushunilmadi.", exc_info=True)
            return False
        if turn is None:
            return False
        try:
            if turn.reply:
                extra = private_location(turn.location)
                sent = await message.answer(f"{turn.reply}\n{extra['text']}".strip(), parse_mode=None,
                                            reply_markup=extra["reply_markup"])
                await presence_talk.replied(db, person, get_local_now(), int(sent.message_id))
        except Exception:
            logger.error("[PRESENCE] Shaxsiy javob yuborilmadi.", exc_info=True)
        return True


async def handle_reaction(event: Any, db: Any) -> bool:
    """Savolga reaksiya bosgan xodim uni koʻrgan: shaxsiy chatda jonli lokatsiya soʻraladi.

    Reaksiyaning oʻzi "keldi" demaydi. Salomga bosilgan reaksiyadan keyin savol oʻz vaqtida beriladi."""
    user, chat_id = getattr(event, "user", None), int(event.chat.id)
    if not presence_chat.enabled() or user is None or user.is_bot or not event.new_reaction:
        return False
    uid, private = int(user.id), chat_id == int(user.id)
    person = next((p for p in presence_chat.staff() if p.telegram_id == uid), None)
    if person is None or not (private or chat_id == presence_chat.group_id()):
        return False
    async with _turns[uid]:
        now = get_local_now()
        day = now.date().isoformat()
        row = await presence_chat.get(db, day, uid)
        if row is None or row["status"] != presence_chat.ASKED or (private and int(row["asks"]) < 2):
            return False
        asked = (await presence_talk.load(db, day, uid)).message_id if private else row["message_id"]
        if asked is None or int(asked) != int(event.message_id):
            return False
        extra, text = private_location(lead=presence_location.IF_IN_OFFICE), presence_talk.saw(person, now)
        sent = await event.bot.send_message(uid, f"{text}\n{extra['text']}", parse_mode=None,
                                            reply_markup=extra["reply_markup"])
        await presence_chat._set(db, day, uid, status=presence_chat.UNCLEAR)
        await presence_talk.said(db, person, text, now, int(sent.message_id))
        return True


async def is_answer(message: Any, db: Any) -> bool:
    user, text = getattr(message, "from_user", None), getattr(message, "text", None) or ""
    if (not presence_chat.enabled() or user is None or user.is_bot or not text or text.startswith("/")
            or message.chat.id != presence_chat.group_id()):
        return False
    reply = getattr(message, "reply_to_message", None)
    # Forum mavzusidagi oddiy xabarda reply mavzu boshiga ishora qiladi, bu haqiqiy javob emas.
    if reply is not None and getattr(reply, "forum_topic_created", None):
        reply = None
    reply_to, now = None if reply is None else int(reply.message_id), get_local_now()
    try:
        if await presence_chat.expects(db, telegram_id=int(user.id), reply_to=reply_to, text=text, now=now):
            return True
        # Boshqa odam (masalan rahbar) xodim oʻrniga javob berdi: "Kappanboy bugun online ishlaydi".
        return await presence_others.whose_answer(
            db, sender_id=int(user.id), reply_to=reply_to, text=text, now=now,
            people=presence_chat.staff()) is not None
    except Exception:
        logger.error("[PRESENCE] Filtrda xato.", exc_info=True)
        return False


async def handle_answer(message: Any, db: Any) -> None:
    now, uid = get_local_now(), int(message.from_user.id)
    people = presence_chat.staff()
    person = next((p for p in people if p.telegram_id == uid), None)
    reply_msg = getattr(message, "reply_to_message", None)
    if reply_msg is not None and getattr(reply_msg, "forum_topic_created", None):
        reply_msg = None
    asked = getattr(reply_msg, "text", None) or "Ofisdamisiz?"
    try:
        own = await presence_chat.expects(
            db, telegram_id=uid, reply_to=None if reply_msg is None else int(reply_msg.message_id),
            text=message.text, now=now)
        if not own:
            about = await presence_others.whose_answer(
                db, sender_id=uid, reply_to=None if reply_msg is None else int(reply_msg.message_id),
                text=message.text, now=now, people=people)
            if about is not None:
                thanks = await presence_others.record_reply(db, about, asked, message.text, now)
                if thanks:
                    await message.reply(thanks, parse_mode=None)
            return
    except Exception:
        logger.error("[PRESENCE] Boshqa odam javobida xato.", exc_info=True)
        return
    try:
        about_day = await holiday_talk.staff_says(db, person, message.text, now) if person else None
        if about_day:
            await message.reply(about_day, parse_mode=None)
            return
        reply, need_location = await presence_chat.record_answer(
            db, telegram_id=uid, name=person.name if person else "Xodim",
            asked=asked,
            text=message.text, now=now)
        if not reply:
            return
        markup = await location_button(message.bot) if need_location else None
        sent = await message.reply(reply, parse_mode=None, reply_markup=markup)
        await presence_chat.set_message(db, now.date().isoformat(), uid, int(sent.message_id))
    except Exception:
        logger.error("[PRESENCE] Javob berishda xato.", exc_info=True)


async def handle_media_answer(message: Any, db: Any, heard: str) -> None:
    now, uid = get_local_now(), int(message.from_user.id)
    person = next((p for p in presence_chat.staff() if p.telegram_id == uid), None)
    speech = any(getattr(message, k, None) for k in _SPEECH)
    try:
        reply, need_location = await presence_chat.record_answer(
            db, telegram_id=uid, name=person.name if person else "Xodim", asked="Ofisdamisiz?",
            text=heard, now=now, rules=speech)
        if not reply:
            return
        markup = await location_button(message.bot) if need_location else None
        sent = await message.reply(reply, parse_mode=None, reply_markup=markup)
        await presence_chat.set_message(db, now.date().isoformat(), uid, int(sent.message_id))
    except Exception:
        logger.error("[PRESENCE] Rasm/ovozga javob berishda xato.", exc_info=True)


def register_presence_chat_handlers(dispatcher: Any) -> None:
    """Check-in va Hamroh handlerlaridan OLDIN ulanadi, aks holda javobni ular olib qoʻyadi."""
    if getattr(dispatcher, "message", None) is None:
        return
    from src.database_pool import db_pool
    from src.handlers.holiday_reply import register_holiday_handlers

    register_holiday_handlers(dispatcher, db_pool)

    async def _filter(message: Any) -> bool:
        return await is_answer(message, db_pool)

    async def _handler(message: Any) -> None:
        await handle_answer(message, db_pool)

    async def _media_filter(message: Any) -> Any:
        text = await media_answer(message, db_pool)
        return {"heard": text} if text else False

    async def _media_handler(message: Any, heard: str) -> None:
        await handle_media_answer(message, db_pool, heard)

    async def _private_filter(message: Any) -> Any:
        person = private_person(message)
        return {"person": person} if person else False

    async def _private_handler(message: Any, person: presence_chat.Person) -> None:
        from aiogram.dispatcher.event.bases import SkipHandler

        if not await handle_private_answer(message, person, db_pool):
            raise SkipHandler  # kunlik ish, jamoa yordamchisi va boshqa handlerlar oladi

    async def _reaction_handler(event: Any) -> None:
        try:
            await handle_reaction(event, db_pool)
        except Exception:
            logger.error("[PRESENCE] Reaksiyaga javob berilmadi.", exc_info=True)

    if getattr(dispatcher, "message_reaction", None) is not None:
        dispatcher.message_reaction.register(_reaction_handler)
    dispatcher.message.register(_handler, _filter)
    dispatcher.message.register(_private_handler, _private_filter)
    dispatcher.message.register(_media_handler, _media_filter)
