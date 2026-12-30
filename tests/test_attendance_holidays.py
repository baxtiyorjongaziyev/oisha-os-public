"""Bayram kunlari: rasmiy kalendar, rahbardan soʻrab aniqlash va davomat soʻralmasligi."""
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from aiogram import Dispatcher
from aiogram.dispatcher.event.bases import UNHANDLED

from src.handlers import holiday_reply, presence_chat_reply
from src.schedulers import presence_chat_scheduler as scheduler
from src.services.core.attendance import (
    bot_flow, holiday_talk as talk, holiday_words as words, holidays as hd, presence_chat as pc, summary,
)
from src.settings import settings
from tests.test_attendance_auto import LAT, TZ5, env, loc  # noqa: F401
from tests.test_attendance_presence_chat import PEOPLE, SIGMONA, ai, cenv, no_ai  # noqa: F401

OWNER = 777
D30, D31, J1, J2, J3, J4 = (date(2026, 12, 30) + timedelta(days=n) for n in range(6))


def at(day, hhmm="11:00"):
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ5)


@pytest.fixture
def boss(cenv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(type(settings), "OWNER_ID", OWNER, raising=False)
    monkeypatch.setitem(settings.__dict__, "OWNER_ID", OWNER)
    monkeypatch.delenv("OWNER_TOPIC_HR", raising=False)
    group = []

    async def in_group(owner_id, since):
        return list(group)
    monkeypatch.setattr(scheduler, "_owner_in_group", in_group)
    monkeypatch.setitem(talk.hear.__kwdefaults__, "generate", no_ai)
    cenv.group = group
    cenv.holiday = lambda now: scheduler.holiday_tick(cenv.db, cenv.bot, now)
    return cenv


async def decided(db):
    return await hd.decisions(db, D30, date(2027, 12, 31))


# ---- kalendar ----
def test_official_days_follow_the_labour_code_and_the_decree():
    assert [hd.official(d) for d in (D30, D31, J1, J2, J3)] == [None, "Yangi yil arafasi", "Yangi yil", None, None]
    assert hd.official(date(2027, 3, 21)) == hd.official(date(2027, 3, 22)) == "Navroʻz"  # yakshanbadan koʻchgan
    assert hd.official(date(2027, 5, 10)) and hd.official(date(2027, 5, 17)) == "Qurbon hayiti"
    assert hd.official(date(2027, 3, 23)) is None and hd.official(date(2027, 9, 2)) is None


def test_days_before_the_feature_keep_their_old_meaning():
    assert hd.official(date(2026, 12, 8)) is None and hd.official(date(2026, 10, 1)) is None


def test_eid_is_estimated_for_later_years():
    eids = [d for d in hd.days_between(date(2028, 1, 1), date(2028, 12, 31)) if hd.approximate(d)]
    assert date(2028, 2, 27) in eids and date(2028, 5, 5) in eids
    assert hd.approximate(date(2027, 3, 9)) and not hd.approximate(date(2027, 3, 8))


async def test_decision_of_the_boss_beats_the_official_day(cenv):  # noqa: F811
    assert (await hd.calendar(cenv.db, D31, J3)).holidays == {D31, J1}
    await hd.decide(cenv.db, {D31: hd.WORK, J2: hd.OFF}, source="test")
    assert (await hd.calendar(cenv.db, D31, J3)).holidays == {J1, J2}
    audit = cenv.db.conn.execute("SELECT entity_id FROM attendance_audit_logs WHERE action = 'day_decided'").fetchall()
    assert [r["entity_id"] for r in audit] == ["2026-12-31", "2027-01-02"]


# ---- davomat soʻralmaydi ----
async def test_nobody_is_asked_on_a_holiday_and_no_evening_report(cenv):  # noqa: F811
    assert await cenv.tick(at(D31, "10:06")) is None and cenv.bot.sent == []
    assert not await bot_flow.has_scheduled_or_present(cenv.db, D31)
    assert "Sigmona — dam olish kuni" in await bot_flow.today_text(cenv.db, D31)
    rows = await summary.period_summary(cenv.db, D31, J1, today=J1)
    assert {(r["scheduled_days"], r["absent_days"]) for r in rows} == {(0, 0)}


async def test_attendance_is_asked_if_the_boss_said_we_work(cenv):  # noqa: F811
    await hd.decide(cenv.db, {D31: hd.WORK}, source="test")
    assert await cenv.tick(at(D31, "10:06")) == pc.ASKED


async def test_coming_on_a_holiday_is_left_for_review_not_late(cenv):  # noqa: F811
    cenv.clock.t = at(D31, "12:00")
    await loc(cenv.db, cenv.svc, cenv.clock, LAT)
    row = cenv.db.conn.execute("SELECT status, minutes_late FROM attendance_events").fetchone()
    assert (row["status"], row["minutes_late"]) == ("PENDING_REVIEW", 0)


# ---- rahbar bilan suhbat ----
async def test_boss_is_asked_once_like_a_person(boss):
    assert await boss.holiday(at(D30, "09:59")) is False
    assert await boss.holiday(at(D30)) is True
    chat_id, text, _ = boss.bot.sent[0]
    assert chat_id == OWNER and text.startswith("Baxtiyorjon aka, xayrli tong!")
    assert "31-dekabr va 1-yanvar rasman dam olish kunlari" in text and "Biz ham dam olamizmi?" in text
    assert "2-yanvar, shanba oraga tushib qolyapti" in text
    for hhmm in ("11:01", "15:00", "20:59"):
        assert await boss.holiday(at(D30, hhmm)) is False
    for day in (D31, J1, J2, J3, J4):
        assert await boss.holiday(at(day)) is False
    assert len(boss.bot.sent) == 1


async def test_silent_boss_is_reminded_once_before_the_holiday(boss):
    d6 = date(2027, 3, 6)  # shanba; 8-mart dushanba, 9-mart taxminiy hayit
    assert await boss.holiday(at(d6)) and "Hayit sanasi hali taxminiy" in boss.bot.sent[0][1]
    assert await boss.holiday(at(d6 + timedelta(days=1)))
    assert "soʻragandim" in boss.bot.sent[1][1] and "davomat soʻramayman" in boss.bot.sent[1][1]
    assert await boss.holiday(at(d6 + timedelta(days=1), "18:00")) is False
    assert hd.WORK not in (await decided(boss.db)).values()
    assert date(2027, 3, 8) in (await hd.calendar(boss.db, date(2027, 3, 8))).holidays


async def test_yes_settles_official_days_then_the_day_between(boss):
    await boss.holiday(at(D30))
    first = await talk.hear(boss.db, "Ha, dam olamiz", at(D30, "11:05"), here=True)
    assert await decided(boss.db) == {D31: hd.OFF, J1: hd.OFF}
    assert first.reply.startswith("Xoʻp, 31-dekabr va 1-yanvar dam olamiz.") and first.reply.endswith(
        "2-yanvar, shanba-chi, shu kuni ham dam olamizmi?")
    second = await talk.hear(boss.db, "yo'q ishlaymiz", at(D30, "11:06"), here=True)
    assert "2-yanvar ishlaymiz" in second.reply and "?" not in second.reply
    assert (await decided(boss.db))[J2] == hd.WORK
    assert await talk.current(boss.db, at(D31)) == []


async def test_working_holiday_does_not_ask_about_the_day_between(boss):
    await boss.holiday(at(D30))
    answer = await talk.hear(boss.db, "Йўқ, ишлаймиз", at(D30, "11:05"), here=True)
    assert "?" not in answer.reply and await decided(boss.db) == {D31: hd.WORK, J1: hd.WORK}


async def test_hard_answer_goes_to_the_model_and_bad_dates_are_dropped(boss):
    await boss.holiday(at(D30))
    model = ai('{"kunlar": {"2026-12-31": "work", "2027-01-01": "off", "2027-01-03": "work", "2029-01-01": "off",'
               ' "xato": "off", "2027-01-02": "balki"}}')
    await talk.hear(boss.db, "Faqat birinchi yanvar dam", at(D30, "11:05"), here=True, generate=model)
    assert await decided(boss.db) == {D31: hd.WORK, J1: hd.OFF}


async def test_unclear_answer_is_asked_again_and_then_dropped(boss):
    await boss.holiday(at(D30))
    replies = [await talk.hear(boss.db, "dam boʻlsa kerak", at(D30, "11:05"), here=True) for _ in range(3)]
    assert "Tushunmadim" in replies[0].reply and replies[2] is None and await decided(boss.db) == {}


@pytest.mark.parametrize("text", ["3-yanvargacha dam", "31-dekabrdan dam olamiz", "4-yanvardan ishlaymiz",
                                  "yakshanbagacha dam", "dushanbadan ishga chiqamiz"])
def test_open_ended_range_is_left_to_ai(text):
    assert words.by_rules(text, [D31, J1], D30) == {}


async def test_boss_changes_the_decision_by_replying(boss):
    await boss.holiday(at(D30))
    await talk.hear(boss.db, "31-dekabrdan 3-yanvargacha dam", at(D30, "11:05"), here=True)
    assert await decided(boss.db) == dict.fromkeys((D31, J1, J2, J3), hd.OFF)
    row = (await talk._load(boss.db, D30))[0]
    await talk.sent(boss.db, row, 555)
    await talk.hear(boss.db, "yoʻq, 2-yanvar ishlaymiz", at(D31, "20:00"), reply_to=555)
    assert (await decided(boss.db))[J2] == hd.WORK


async def test_other_words_of_the_boss_are_not_taken(boss):
    await boss.holiday(at(D30))
    for text in ("Hisobotni yubor", "31 dekabr hisobotini tayyorla", "mijozga ertaga dam olamiz deb yozing"):
        assert await talk.hear(boss.db, text, at(D30, "11:05"), here=False) is None
    assert await talk.hear(boss.db, "ha", at(D30, "11:05"), here=False) is None
    assert await talk.hear(boss.db, "ha", at(D30, "11:05"), here=True, reply_to=999) is None
    assert await talk.hear(boss.db, "ha", at(D30, "18:00"), here=True) is None
    assert await decided(boss.db) == {}


async def test_boss_may_tell_first_without_a_question(boss):
    answer = await talk.hear(boss.db, "ertaga ishlamaymiz", at(date(2027, 2, 9)))
    assert "10-fevral dam olamiz" in answer.reply
    assert date(2027, 2, 10) in (await hd.calendar(boss.db, date(2027, 2, 10))).holidays


async def test_what_the_boss_wrote_in_the_group_is_not_asked_again(boss):
    boss.group.append("Ertaga va 1-yanvar dam olamiz hammamiz")
    assert await boss.holiday(at(D30)) is True
    text = boss.bot.sent[0][1]
    assert text.startswith("Guruhda yozganingizni koʻrdim: 31-dekabr va 1-yanvar dam olamiz.")
    assert await decided(boss.db) == {D31: hd.OFF, J1: hd.OFF}


# ---- xodimning savoli ----
async def test_staff_claim_pauses_asking_until_the_boss_answers(boss):
    day = date(2027, 3, 10)  # hayit bir kunga surilib qolgan
    reply = await talk.staff_says(boss.db, PEOPLE[0], "Bugun hayit-ku", at(day, "09:05"))
    assert "Baxtiyorjon akadan soʻrayman" in reply
    assert await boss.tick(at(day, "09:10")) is None and boss.bot.sent == []
    assert await boss.holiday(at(day, "09:06"))
    assert "Sigmona bugun, 10-mart ishlaymizmi" in boss.bot.sent[0][1]
    answer = await talk.hear(boss.db, "ha dam", at(day, "09:20"), here=True)
    assert answer.tell == ((SIGMONA, "Baxtiyorjon akadan aniqladim: 10-mart dam olamiz. Yaxshi dam oling!"),)
    assert await boss.tick(at(day, "10:10")) is None
    assert "dam olamiz" in await talk.staff_says(boss.db, PEOPLE[1], "bugun ishlaymizmi?", at(day, "10:11"))


async def test_asking_resumes_when_the_boss_says_we_work(boss):
    day = date(2027, 2, 10)
    await talk.staff_says(boss.db, PEOPLE[0], "bugun dam olish kunimi?", at(day, "09:05"))
    await boss.holiday(at(day, "09:06"))
    await talk.hear(boss.db, "yo'q", at(day, "09:20"), here=True)
    assert await boss.tick(at(day, "09:30")) == pc.ASKED
    assert "ishlaymiz" in await talk.staff_says(boss.db, PEOPLE[1], "bugun ishlaymizmi?", at(day, "09:31"))


async def test_staff_asking_about_an_official_day_gets_the_answer_later(boss):
    reply = await talk.staff_says(boss.db, PEOPLE[0], "Ertaga ishlaymizmi?", at(D30, "10:30"))
    assert reply.startswith("Ertaga, 31-dekabr rasman dam olish kuni (Yangi yil arafasi).")
    await boss.holiday(at(D30))
    assert "31-dekabr va 1-yanvar" in boss.bot.sent[0][1]
    assert (await talk.hear(boss.db, "ha", at(D30, "11:05"), here=True)).tell[0][0] == SIGMONA


@pytest.mark.parametrize("text,day", [
    ("Bugun bayram-ku", 0), ("bugun dam olish kuni emasmi", 0), ("Ertaga ishga chiqamizmi?", 1), ("эртага дам оламизми", 1),
    ("bugun dam olish kunim", None), ("bugun mijoz bilan bayram", None), ("bugun kelmayman", None),
    ("bugun bayram postini tayyorlayman", None), ("yoʻldaman", None),
])
def test_staff_words(text, day):
    assert words.staff_day(text, D30) == (None if day is None else D30 + timedelta(days=day))


# ---- Telegram ----
async def test_owner_message_reaches_the_talk_and_the_rest_passes_on(boss, monkeypatch):
    from src import database_pool

    monkeypatch.setattr(database_pool, "db_pool", boss.db)
    monkeypatch.setattr(holiday_reply, "get_local_now", lambda: at(D30, "11:05"))
    await talk.staff_says(boss.db, PEOPLE[0], "Ertaga ishlaymizmi?", at(D30, "10:30"))
    await boss.holiday(at(D30))
    dispatcher, passed, replies = Dispatcher(), [], []
    presence_chat_reply.register_presence_chat_handlers(dispatcher)

    async def next_handler(message):
        passed.append(message.text)
    dispatcher.message.register(next_handler)

    async def answer(text, **kw):
        replies.append(text)
        return NS(message_id=900)
    for text in ("Hisobotni yubor", "ha dam olamiz"):
        message = NS(text=text, from_user=NS(id=OWNER, is_bot=False), chat=NS(id=OWNER, type="private"), bot=boss.bot,
                     reply_to_message=None, message_thread_id=None, answer=answer)
        assert await dispatcher.message.trigger(message) is not UNHANDLED
    assert passed == ["Hisobotni yubor"] and len(replies) == 1
    assert boss.bot.sent[-1][0] == SIGMONA and (await talk._load(boss.db, D30))[0].message_id == 900


@pytest.mark.parametrize("heard,topic,said", [
    ("Xullas, 31 yakshanbagacha dam, dushanbadan ishga chiqamiz.", None, "3-yanvar dam olamiz, 4-yanvar ishlaymiz"),
    ("", None, "eshita olmadim"),
    ("Xullas, 31 yakshanbagacha dam, dushanbadan ishga chiqamiz.", 42, None),  # boshqa mavzudagi ovoz ochilmaydi
])
async def test_voice_answer_is_heard_without_a_reply(boss, monkeypatch, heard, topic, said):
    opened, replies = [], []

    async def listen(message):
        opened.append(message)
        return heard

    async def model(system, prompt):
        return json.dumps({"kunlar": {**{str(d): "off" for d in (D31, J1, J2, J3)}, str(J4): "work"}})

    async def answer(text, **kw):
        replies.append(text)
        return NS(message_id=900)
    monkeypatch.setattr(presence_chat_reply, "_see_and_hear", listen)
    monkeypatch.setattr(holiday_reply, "get_local_now", lambda: at(D30, "11:01"))
    monkeypatch.setitem(talk.hear.__kwdefaults__, "generate", model)
    await boss.holiday(at(D30))
    message = NS(text=None, voice=NS(file_id="v"), from_user=NS(id=OWNER, is_bot=False), bot=boss.bot, answer=answer,
                 chat=NS(id=OWNER, type="private"), reply_to_message=None, message_thread_id=topic)
    assert await holiday_reply.handle_owner(message, boss.db) is (said is not None)
    assert len(opened) == (said is not None) and [said in r for r in replies] == [True] * (said is not None)
    assert len(await decided(boss.db)) == (5 if heard and topic is None else 0)
