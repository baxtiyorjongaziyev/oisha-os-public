"""Xodim bilan shaxsiy chatdagi davomat suhbati (owner, 2026-12-23).

Bot avval odamdek hol-ahvol soʻraydi, javobiga qarab ofisga chiqqan-chiqmaganini yumshoq
aniqlaydi. Suhbatning oxirgi gaplari faqat shu kun saqlanadi. Ishga oid boshqa gaplar
ushlanmaydi: ular kunlik "eng muhim ish" va jamoa yordamchisiga oʻtadi.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from src.private_identity import real_text
from src.services.core.attendance import (
    class_hours, presence_chat as pc, presence_location as location, presence_words as words, repo,
)
from src.services.core.crm.stage_sla import SELLER_TOPICS
from src.services.core.name_checks.digest import KAPPANBOY_TOPIC_ID

logger = logging.getLogger(__name__)

# Sotuv guruhida har kimning oʻz mavzusi. "General" ga davomat yozilmaydi.
TOPICS = {**SELLER_TOPICS, real_text("kappanboy"): KAPPANBOY_TOPIC_ID}
UNRELATED = "unrelated"
MAX_UNCLEAR = 3
KEEP_TURNS, TURN_CHARS = 8, 200
JUST_SAID_S = 3
MAX_TALK_CHARS = 300  # undan uzun gap ish haqida: suhbat deb olinmaydi

_DDL = """CREATE TABLE IF NOT EXISTS attendance_presence_talk (
    day TEXT NOT NULL,
    telegram_id INTEGER NOT NULL,
    turns TEXT NOT NULL DEFAULT '[]',
    said_at INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER,
    is_open INTEGER NOT NULL DEFAULT 0,
    followed_up INTEGER NOT NULL DEFAULT 0,
    unreachable INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, telegram_id))"""

_GREETINGS = (
    "{name}, assalomu alaykum! {salute}, kayfiyatlar qalay?",
    "{name}, assalomu alaykum! Yaxshi dam oldingizmi?",
    "{name}, {salute_low}! Kuningiz qanday boshlanyapti?",
)
_CLASS_GREETING = "{name}, assalomu alaykum! Bugungi dars qalay oʻtdi?"
_ASKS = (
    "{name}, ofisga yoʻlga chiqdingizmi?",
    "{name}, bugun ofisga yoʻldamisiz?",
)
_FOLLOW_UP = "{name}, ofisga yetib keldingizmi?"
_FOLLOW_UP_OFFICE = "{name}, kelganingiz hali belgilanmadi."
_TOPIC = "{name}, shaxsiy chatda yozgandim, koʻrdingizmi? Bugun ofisdamisiz?"
_TOPIC_AGAIN = "{name}, sizdan xabar yoʻq, tinchlikmi? Bugun ofisdamisiz?"
_TOPIC_UNREACHABLE = (
    "{name}, {salute_low}! Ofisga yoʻlga chiqdingizmi? Sizga shaxsiy chatda yoza olmadim: "
    "@{bot} ga kirib, /start bosib qoʻying."
)
_SAW = "{name}, savolimni koʻribsiz, rahmat! Hozir ofisdamisiz?"
_UNCLEAR_REPLIES = (
    "Yaxshi, rahmat! Ofisga yoʻlga chiqdingizmi?",
    "Tushunarli. Ofisga taxminan qachon yetib kelasiz?",
    "Xoʻp. Bugun ofisga kelasizmi yoki boshqa joydan ishlaysizmi?",
)
_ENOUGH = "Mayli, band boʻlsangiz, keyinroq yozarsiz."


@dataclass(frozen=True)
class Chat:
    turns: tuple[tuple[str, str], ...] = ()  # (kim, gap): "oisha" yoki "xodim"
    said_at: int = 0
    message_id: Optional[int] = None
    is_open: bool = False
    followed_up: bool = False
    unreachable: bool = False


@dataclass(frozen=True)
class Turn:
    reply: str
    location: Optional[str] = None  # office yoki on_way: javobga jonli lokatsiya soʻrovi qoʻshiladi


async def init_table(db) -> None:
    await pc.init_table(db)
    await db.execute(_DDL)
    await db.commit()


async def load(db, day: str, telegram_id: int) -> Chat:
    row = await repo.one(db, "SELECT * FROM attendance_presence_talk WHERE day = ? AND telegram_id = ?",
                         [day, telegram_id])
    if row is None:
        return Chat()
    return Chat(tuple((who, said) for who, said in json.loads(row["turns"])), int(row["said_at"]),
                None if row["message_id"] is None else int(row["message_id"]),
                bool(row["is_open"]), bool(row["followed_up"]), bool(row["unreachable"]))


async def _save(db, day: str, telegram_id: int, **values: Any) -> None:
    """Shu kungi suhbatni yangilaydi, oldingi kunlarnikini oʻchiradi."""
    allowed = {"turns", "said_at", "message_id", "is_open", "followed_up", "unreachable"}
    if not values.keys() <= allowed:
        raise ValueError(sorted(values.keys() - allowed))
    await db.execute("DELETE FROM attendance_presence_talk WHERE day < ?", [day])
    await db.execute("INSERT INTO attendance_presence_talk (day, telegram_id) VALUES (?, ?)"
                     " ON CONFLICT (day, telegram_id) DO NOTHING", [day, telegram_id])
    columns = ", ".join(f"{column} = ?" for column in values)
    await db.execute(f"UPDATE attendance_presence_talk SET {columns} WHERE day = ? AND telegram_id = ?",  # nosec B608 - column allow-list
                     [*values.values(), day, telegram_id])
    await db.commit()


def _with(chat: Chat, *said: tuple[str, str]) -> str:
    turns = [*chat.turns, *((who, text[:TURN_CHARS]) for who, text in said if text)]
    return json.dumps(turns[-KEEP_TURNS:], ensure_ascii=False)


async def said(db, person: pc.Person, text: str, now: datetime, message_id: int, *, follow_up: bool = False) -> None:
    """Oisha oʻzi yozgan savol yetib bordi: endi javob kutiladi."""
    day = now.date().isoformat()
    chat = await load(db, day, person.telegram_id)
    await _save(db, day, person.telegram_id, turns=_with(chat, ("oisha", text)), said_at=int(now.timestamp()),
                message_id=message_id, is_open=1, followed_up=int(chat.followed_up or follow_up))


async def replied(db, person: pc.Person, now: datetime, message_id: int) -> None:
    """Javob yetib bordi. Vaqt AI oʻylagandan keyin olinadi: shungacha yozilgan gap eski savolga tegishli."""
    await _save(db, now.date().isoformat(), person.telegram_id, message_id=message_id, said_at=int(now.timestamp()))


async def mark_unreachable(db, person: pc.Person, now: datetime, *, followed_up: bool) -> None:
    await _save(db, now.date().isoformat(), person.telegram_id, unreachable=1, followed_up=int(followed_up))


def _pick(templates: tuple[str, ...], person: pc.Person, now: datetime) -> str:
    return _fill(templates[(now.toordinal() + person.telegram_id) % len(templates)], person, now)


def _fill(template: str, person: pc.Person, now: datetime, **extra: str) -> str:
    salute = "Xayrli tong" if now.hour < 12 else "Xayrli kun"
    return template.format(name=person.name, salute=salute, salute_low=salute.lower(), **extra)


async def greeting(person: pc.Person, now: datetime, recent: list[str], generate: pc.Generate = pc._generate) -> str:
    """Birinchi xabar: faqat hol-ahvol. Ofis va davomat keyingi gapda soʻraladi."""
    after_class = class_hours.starts_with_class(person.telegram_id, now.date())
    fallback = _fill(_CLASS_GREETING, person, now) if after_class else _pick(_GREETINGS, person, now)
    prompt = (
        f"{person.name} bilan shaxsiy chatda bugungi birinchi suhbatni boshla. Bitta qisqa xabar: salom va hol-ahvol haqida "
        "bitta yengil savol. Ofis, kelish vaqti, kechikish, davomat va ish topshiriqlarini tilga olma. "
        f"Koʻpi bilan 2 gap, ism bilan boshla. Hozir soat {now:%H:%M}.\n"
        f"{'Bugun ertalab oʻqishda darsi bor edi, shuni soʻra.' if after_class else ''}\n"
        f"Uning guruhdagi oxirgi gaplari:\n{json.dumps(recent[-5:], ensure_ascii=False)}\nNamuna: {fallback}\n"
        "Faqat xabar matnini yoz."
    )
    try:
        text = pc._clean(await generate(pc._STYLE, prompt))
    except Exception as exc:  # noqa: BLE001 - AI ishlamasa tayyor gap ketadi
        logger.warning("[PRESENCE] salom AI bilan tuzilmadi: %s", type(exc).__name__)
        text = ""
    ok = (text.lower().startswith(person.name.lower()) and "?" in text
          and not re.search(r"ofis|davomat|kechik|lokatsiya", text.lower()))
    return text if ok else fallback


def question(person: pc.Person, status: Optional[str], now: datetime, *, follow_up: bool) -> str:
    if not follow_up:
        return _pick(_ASKS, person, now)
    return _fill(_FOLLOW_UP_OFFICE if status == pc.OFFICE else _FOLLOW_UP, person, now)


def topic_question(person: pc.Person, now: datetime, bot_username: str, *, failed_now: bool, unreachable: bool) -> str:
    template = _TOPIC_UNREACHABLE if failed_now else _TOPIC_AGAIN if unreachable else _TOPIC
    return _fill(template, person, now, bot=bot_username)


def saw(person: pc.Person, now: datetime) -> str:
    """Savolga soʻz oʻrniga reaksiya bosgan xodimga."""
    return _fill(_SAW, person, now)


def _last_question(chat: Chat) -> str:
    return next((text for who, text in reversed(chat.turns) if who == "oisha"), "")


async def understand(person: pc.Person, chat: Chat, text: str,
                     generate: pc.Generate = pc._generate) -> tuple[str, str]:
    """(holat, javob). AI ishlamasa soʻz qoidalari; suhbatga aloqasi yoʻq gap — UNRELATED."""
    status, reply = pc.by_rules(text) or words.yes_status(_last_question(chat), text), ""
    status = status or (pc.UNCLEAR if words.small_talk(text) else UNRELATED)
    history = [{"kim": "Oisha" if who == "oisha" else person.name, "gap": said_} for who, said_ in chat.turns]
    prompt = (
        f"Shaxsiy chatdagi suhbat:\n{json.dumps(history, ensure_ascii=False)}\n"
        f"{person.name} hozir yozdi: {json.dumps(text[:1000], ensure_ascii=False)}\n"
        "Sen uning bugun ofisga kelishini suhbat orasida bilib olmoqchisan. "
        "JSON qaytar: {\"status\": ..., \"reply\": ...}. status: office (hozir ofisda), on_way (yoʻlda yoki bugun "
        "keyinroq keladi), remote (boshqa joydan ishlaydi), sick, off (bugun ishlamaydi), unclear (salomlashdi, "
        "hol-ahvol aytdi, hali chiqmagan yoki aniq aytmadi), unrelated (mijoz, vazifa yoki boshqa ish haqida alohida gap). "
        "reply: avval gapiga mos iliq javob, savol bergan boʻlsa unga ham javob. unclear boʻlsa, oxirida ofisga "
        "chiqqani yoki qachon yetib borishi haqida bitta yengil savol; oldingi savolni soʻzma-soʻz takrorlama. "
        "Boshqa holatlarda savol berma. Koʻpi bilan 2 gap. Lokatsiya va davomatni tilga olma."
    )
    try:
        raw = await generate(pc._STYLE, prompt)
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        if data.get("status") in (*pc._ANSWERS, UNRELATED):
            status, reply = data["status"], pc._clean(data.get("reply"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[PRESENCE] suhbat AI bilan tushunilmadi: %s", type(exc).__name__)
    if status == pc.UNCLEAR and "?" not in reply:
        reply = ""
    return status, reply


def _priority_asked_later(telegram_id: int, chat: Chat, now: datetime) -> bool:
    """Kunlik "eng muhim ish" savoli keyinroq ketgan va javobsiz: "ha" degani oʻshanga tegishli."""
    from src.services.core.daily_priority import engine, state
    from src.services.core.daily_priority.team import find_member

    try:
        member = find_member(telegram_id)
        entry = state.get_entry(state.load(), now.date().isoformat(), member["key"]) if member else None
        if not engine.is_awaiting_reply(entry):
            return False
        stamps = [entry.get(key) for key in ("proposed_at", "nudge_sent", "followup_sent")]
        return any(datetime.fromisoformat(s).timestamp() >= chat.said_at for s in stamps if s)
    except Exception:  # noqa: BLE001 - kunlik ish holati ochilmasa davomat suhbati toʻxtamaydi
        logger.warning("[PRESENCE] kunlik ish holati oʻqilmadi", exc_info=True)
        return False


def _takes(row, chat: Chat, text: str, telegram_id: int, reply_to: Optional[int], now: datetime) -> bool:
    """Shu xabar davomat suhbatining davomi boʻlishi mumkinmi (AI chaqirilishidan oldin)."""
    if row is None or row["status"] in (pc.REMOTE, pc.SICK, pc.OFF):
        return False
    if reply_to is not None:
        return reply_to == chat.message_id
    if int(now.timestamp()) - max(int(row["last_ask_at"]), chat.said_at) > pc.FREE_TEXT_S:
        return False
    if words.clear_status(text) is not None or location.asks_help(row, text):
        return True
    return chat.is_open and len(text) <= MAX_TALK_CHARS and not _priority_asked_later(telegram_id, chat, now)


async def expects_voice(db, telegram_id: int, now: datetime) -> bool:
    """Ovozli xabar faqat Oisha javob kutayotganda ochiladi."""
    day = now.date().isoformat()
    return _takes(await pc.get(db, day, telegram_id), await load(db, day, telegram_id), "", telegram_id, None, now)


def _typed_before_question(chat: Chat, text: str, sent_at: datetime) -> bool:
    """Savolimizni oʻqimasdan yozilgan ikkinchi gap ("yaxshi", "rahmat"): ustiga yana savol berilmaydi."""
    return (len(chat.turns) > 1 and sent_at.timestamp() - chat.said_at < JUST_SAID_S and words.small_talk(text)
            and pc.by_rules(text) is None and words.yes_status(_last_question(chat), text) is None)


async def listen(db, person: pc.Person, text: str, now: datetime, *, sent_at: Optional[datetime] = None,
                 reply_to: Optional[int] = None, generate: pc.Generate = pc._generate) -> Optional[Turn]:
    """Xodimning gapini tushunib, holatni yozadi. None — gap davomatga tegishli emas."""
    day, uid = now.date().isoformat(), person.telegram_id
    row, chat = await pc.get(db, day, uid), await load(db, day, uid)
    if pc.arrived(text):
        status, reply = pc.OFFICE, ""
        if row is None:
            await pc.claim(db, person, now)
    elif not _takes(row, chat, text, uid, reply_to, now):
        return None
    elif _typed_before_question(chat, text, sent_at or now):
        await _save(db, day, uid, turns=_with(chat, ("xodim", text)))
        return Turn("")
    elif location.asks_help(row, text):
        if await location.checked_in(db, uid, day):
            return None
        reply = await location.help_reply(person.name, text, generate)
        await _save(db, day, uid, turns=_with(chat, ("xodim", text), ("oisha", reply)), said_at=int(now.timestamp()))
        return Turn(reply, row["status"])
    else:
        status, reply = await understand(person, chat, text, generate)
        if status == UNRELATED:
            return None
    unclear = int(row["unclear"]) + 1 if status == pc.UNCLEAR else 0
    keep_asking = 0 < unclear <= MAX_UNCLEAR
    if status == pc.UNCLEAR:
        reply = (reply or _UNCLEAR_REPLIES[unclear - 1]) if keep_asking else _ENOUGH
    reply = reply or pc._REPLIES[status]
    await pc._set(db, day, uid, status=status, unclear=unclear)
    await _save(db, day, uid, turns=_with(chat, ("xodim", text), ("oisha", reply)),
                said_at=int(now.timestamp()), is_open=int(keep_asking))
    return Turn(reply, await location.needed(db, uid, day, status, None if row is None else row["status"]))
