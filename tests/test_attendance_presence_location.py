"""Suhbatda jonli lokatsiya soʻrash. Telegramga ham, AI ga ham haqiqiy soʻrov ketmaydi."""
from datetime import timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from aiogram import Dispatcher

from src.handlers import presence_chat_reply as handler
from src.services.core.attendance import (
    auto_presence, face_verify, presence_chat as pc, presence_location as pl, presence_talk as talk,
)
from src.services.core.dispatcher import handlers_attendance as located
from tests.test_attendance_auto import FAR_LAT, LAT, LON, env, events, loc  # noqa: F401
from tests.test_attendance_presence_chat import PEOPLE, SIGMONA, ai, at, cenv, no_ai  # noqa: F401
from tests.test_attendance_presence_talk import DAY, NOW, SIGMON, greeted, priority_file, say, status  # noqa: F401


@pytest.fixture(autouse=True)
def no_face(monkeypatch):
    monkeypatch.setattr(face_verify, "required", lambda: False)


def test_office_text_asks_live_location_and_keeps_the_button():
    office = handler.private_location()
    assert office["text"].startswith("Jonli lokatsiyangizni yuboring, «keldingiz» deb")
    assert "«Jonli lokatsiyani ulashish»" in office["text"]
    assert office["reply_markup"].keyboard[0][0].request_location
    way = handler.private_location(pc.ON_WAY)
    assert "yoqib qoʻying" in way["text"] and way["reply_markup"] is None
    assert handler.private_location(None) == {"text": "", "reply_markup": None}


def test_face_check_still_goes_first(monkeypatch):
    monkeypatch.setattr(face_verify, "required", lambda: True)
    assert "/keldim" in handler.private_location()["text"]
    assert handler.private_location(pc.ON_WAY)["text"] == ""


async def test_on_the_way_is_asked_once(greeted):  # noqa: F811
    assert (await say(greeted, "yoʻldaman")).location == pc.ON_WAY
    assert (await say(greeted, "yoʻldaman, 10 daqiqada yetib boraman", minute=5)).location is None
    assert (await say(greeted, "keldim", minute=20)).location == pc.OFFICE


async def test_checked_in_person_is_not_asked(greeted):  # noqa: F811
    greeted.clock.t = NOW
    assert await loc(greeted.db, greeted.svc, greeted.clock, LAT) == "check_in"
    assert (await say(greeted, "ofisdaman")).location is None


async def test_question_about_location_is_answered_in_the_talk(greeted):  # noqa: F811
    assert await say(greeted, "lokatsiya kerakmi?") != talk.Turn(pl.PRIVACY, pc.OFFICE)  # hali soʻralmagan
    await say(greeted, "ofisdaman", minute=3)
    for minute, text in enumerate(("qanday yuboraman?", "Локация нимага керак", "lokatsiyam chiqmayapti"), 4):
        assert await say(greeted, text, minute=minute) == talk.Turn(pl.PRIVACY, pc.OFFICE)
    warm = "Tushunaman, bir marta yuborsangiz boʻldi."
    assert (await say(greeted, "lokatsiya yuborgim kelmayapti", minute=8, generate=ai(warm))).reply == warm
    assert await status(greeted) == pc.OFFICE
    for other in ("narx qanday?", "rahmat", "mijozga taklif yubordim", "mijoz lokatsiya yubordi"):
        assert await say(greeted, other, minute=9) is None
    greeted.clock.t = NOW
    assert await loc(greeted.db, greeted.svc, greeted.clock, LAT) == "check_in"
    assert await say(greeted, "lokatsiya yubordim", minute=10) is None  # belgi qoʻyilgan, suhbat tugagan


async def test_reply_from_group_topic_also_asks_live_location(cenv):  # noqa: F811
    now = at(22, "10:06")
    await pc.claim(cenv.db, PEOPLE[0], now)
    args = dict(telegram_id=SIGMONA, name="Sigmona", asked="?", now=now, generate=no_ai)
    reply, button = await pc.record_answer(cenv.db, text="yoʻldaman", **args)
    assert button and "jonli lokatsiyangizni yoqib qoʻying" in reply
    assert await pc.record_answer(cenv.db, text="yoʻldaman", **args) == (pc._REPLIES[pc.ON_WAY], False)


@pytest.fixture
async def live(greeted, monkeypatch):  # noqa: F811
    """Haqiqiy lokatsiya handleri, vaqtinchalik baza bilan."""
    from src import database_pool, time_utils

    now = {"t": NOW + timedelta(minutes=3)}
    monkeypatch.setattr(database_pool, "db_pool", greeted.db)
    monkeypatch.setattr(time_utils, "get_local_now", lambda: now["t"])
    monkeypatch.setattr(auto_presence, "get_local_now", lambda: now["t"])
    monkeypatch.setattr(auto_presence, "_default_service", lambda db: greeted.svc)
    monkeypatch.setattr(located, "location_rejection", lambda *a, **k: None)
    said = []

    async def answer(text, **kw):
        said.append(text)

    async def send(lat, minute, *, edited, accuracy=15.0, live_period=3600):
        now["t"] = greeted.clock.t = NOW + timedelta(minutes=minute)
        await located.handle_location(NS(
            chat=NS(type="private", id=SIGMONA), from_user=NS(id=SIGMONA), answer=answer,
            location=NS(latitude=lat, longitude=LON, horizontal_accuracy=accuracy, live_period=live_period),
            date=now["t"].astimezone(timezone.utc)), edited=edited)
    return NS(env=greeted, send=send, said=said)


async def test_live_location_on_the_way_marks_arrival_by_itself(live):
    await live.send(FAR_LAT, 3, edited=False)
    assert "Oʻchirmay turing" in live.said[0] and await status(live.env) == pc.ON_WAY
    await live.send(FAR_LAT, 20, edited=True)
    assert len(live.said) == 1 and events(live.env.db) == []
    await live.send(LAT, 35, edited=True)
    assert events(live.env.db) == ["check_in"] and "Keldingiz" in live.said[1]


@pytest.mark.parametrize("lat, accuracy, live_period", [(FAR_LAT, 15.0, None), (LAT, 500.0, 900)])
async def test_silent_location_is_not_reported_as_no_answer(live, monkeypatch, lat, accuracy, live_period):
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    await live.send(lat, 3, edited=False, accuracy=accuracy, live_period=live_period)
    assert await status(live.env) == pc.UNCLEAR and events(live.env.db) == []
    for minute in range(4, 230):
        await live.env.tick(NOW + timedelta(minutes=minute))
    assert live.env.owner == [] and "yetib keldingizmi" in live.env.bot.sent[-1][1]


async def test_location_does_not_change_a_known_answer(greeted):  # noqa: F811
    await pc.give_up(greeted.db, DAY, SIGMONA)
    await pl.shared(greeted.db, SIGMONA, NOW + timedelta(minutes=2), on_way=True)
    assert await status(greeted) == pc.ON_WAY  # rahbarga xabar ketgandan keyin ham javob hisoblanadi
    await say(greeted, "kasalman")
    await pl.shared(greeted.db, SIGMONA, NOW + timedelta(minutes=5), on_way=True)
    assert await status(greeted) == pc.SICK
    await pl.shared(greeted.db, 999, NOW, on_way=True)
    assert await pc.get(greeted.db, DAY, 999) is None


def reaction(env_, chat_id, message_id, uid=SIGMONA, new=("💯",)):
    return NS(user=NS(id=uid, is_bot=False), chat=NS(id=chat_id), message_id=message_id,
              new_reaction=list(new), bot=env_.bot)


async def test_reaction_to_the_topic_question_continues_in_private(cenv, monkeypatch):  # noqa: F811
    """2026-12-24: xodim mavzudagi savolga 💯 bosgan, rahbarga esa "javob bermadi" deb yozilgan."""
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    for hhmm in ("09:00", "09:20", "10:00"):
        await cenv.tick(at(22, hhmm))
    group, asked = pc.group_id(), len(cenv.bot.sent) + 100
    assert cenv.bot.sent[-1][0] == group
    monkeypatch.setattr(handler, "get_local_now", lambda: at(22, "10:03"))
    for wrong in (reaction(cenv, group, 5), reaction(cenv, group, asked, uid=5), reaction(cenv, group, asked, new=())):
        assert await handler.handle_reaction(wrong, cenv.db) is False
    assert await handler.handle_reaction(reaction(cenv, group, asked), cenv.db) is True
    chat_id, text, kw = cenv.bot.sent[-1]
    assert chat_id == SIGMONA and "ofisdamisiz?" in text and "Ofisda boʻlsangiz, jonli lokatsiyangizni" in text
    assert kw["reply_markup"].keyboard[0][0].request_location and events(cenv.db) == []
    assert await handler.handle_reaction(reaction(cenv, group, asked), cenv.db) is False  # ikkinchi marta yozilmaydi
    done = await talk.listen(cenv.db, SIGMON, "ha", at(22, "10:05"), generate=no_ai)
    assert done.location == pc.OFFICE
    for minute in range(6, 180):
        await cenv.tick(at(22, "10:00") + timedelta(minutes=minute))
    assert cenv.owner == []


async def test_reaction_to_the_greeting_is_not_an_answer(greeted, monkeypatch):  # noqa: F811
    monkeypatch.setattr(handler, "get_local_now", lambda: NOW + timedelta(minutes=2))
    assert await handler.handle_reaction(reaction(greeted, SIGMONA, 101), greeted.db) is False
    assert await status(greeted) == pc.ASKED and len(greeted.bot.sent) == 1


def test_reactions_are_registered_and_requested():
    from src.services.core.telegram.ai_features.models import BOT_API_10_ALLOWED_UPDATES

    dispatcher = Dispatcher()
    handler.register_presence_chat_handlers(dispatcher)
    assert dispatcher.message_reaction.handlers and "message_reaction" in BOT_API_10_ALLOWED_UPDATES
