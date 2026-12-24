"""Shaxsiy chatdagi davomat suhbati. Telegramga ham, AI ga ham haqiqiy soʻrov ketmaydi."""
import json
from datetime import timedelta

import pytest
from aiogram import Dispatcher
from aiogram.dispatcher.event.bases import UNHANDLED

from src.handlers import presence_chat_reply as handler
from src.services.core.attendance import presence_chat as pc, presence_talk as talk
from src.services.core.daily_priority import state
from tests.test_attendance_auto import env  # noqa: F401
from tests.test_attendance_presence_chat import PEOPLE, SIGMONA, TETAMURA, ai, at, cenv, no_ai  # noqa: F401

DAY = "2026-12-22"
SIGMON, TETAMURABONU = PEOPLE
NOW = at(22, "09:00")


@pytest.fixture(autouse=True)
def priority_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DAILY_PRIORITY_STATE_FILE", str(tmp_path / "priority.json"))


@pytest.fixture
async def greeted(cenv):  # noqa: F811
    await cenv.tick(NOW)
    return cenv


async def say(env_, text, minute=2, person=SIGMON, generate=no_ai, **kw):
    return await talk.listen(env_.db, person, text, NOW + timedelta(minutes=minute), generate=generate, **kw)


async def status(env_, uid=SIGMONA):
    return (await pc.get(env_.db, DAY, uid))["status"]


async def test_small_talk_leads_gently_to_the_question(greeted):
    first = await say(greeted, "Yaxshi rahmat, oʻzingizchi?")
    assert "?" in first.reply and "ofis" in first.reply.lower()
    assert await status(greeted) == pc.UNCLEAR
    done = await say(greeted, "ha", minute=3)
    assert done == talk.Turn(pc._REPLIES[pc.ON_WAY], pc.ON_WAY) and await status(greeted) == pc.ON_WAY


async def test_model_sees_the_talk_and_writes_the_reply(greeted):
    seen = []

    async def model(system, prompt):
        seen.append(prompt)
        return json.dumps({"status": "unclear", "reply": "Rahmat, menda ham yaxshi. Yoʻlga chiqdingizmi?"})
    turn = await say(greeted, "yaxshi, sizda-chi?", generate=model)
    assert turn.reply.startswith("Rahmat, menda ham yaxshi")
    await say(greeted, "endi chiqaman", minute=4, generate=model)
    assert "yaxshi, sizda-chi?" in seen[1] and "Rahmat, menda ham yaxshi" in seen[1]


async def test_unclear_reply_without_question_is_replaced(greeted):
    turn = await say(greeted, "hmm", generate=ai('{"status":"unclear","reply":"Tushunarli."}'))
    assert "?" in turn.reply


async def test_talk_stops_after_three_unclear_answers(greeted):
    replies = [(await say(greeted, "hmm", minute=m)).reply for m in (1, 2, 3, 4)]
    assert all("?" in r for r in replies[:3]) and len(set(replies)) == 4 and "?" not in replies[3]
    assert await say(greeted, "hmm", minute=5) is None


async def test_work_message_is_left_to_other_handlers(greeted):
    for text in ("vazifalarimni ber", "mijozga taklif yubordim", "x" * 400):
        assert await say(greeted, text) is None
    assert await say(greeted, "mijoz yoʻlda ekan", generate=ai('{"status":"unrelated","reply":""}')) is None
    assert await status(greeted) == pc.ASKED


async def test_nothing_is_taken_without_a_question(cenv):  # noqa: F811
    assert await say(cenv, "yaxshi rahmat") is None
    assert await say(cenv, "yoʻldaman") is None


async def test_reply_to_another_message_is_not_ours(greeted):
    assert await say(greeted, "ha", reply_to=555) is None
    assert (await say(greeted, "yaxshi", reply_to=101)).reply


async def test_office_needs_location_and_never_checks_in(greeted):
    turn = await say(greeted, "ofisdaman")
    assert turn.location == pc.OFFICE
    assert greeted.db.conn.execute("SELECT COUNT(*) FROM attendance_events").fetchone()[0] == 0


async def test_second_small_talk_typed_before_our_question_is_not_answered_twice(greeted):
    await say(greeted, "yaxshi")
    sent = NOW + timedelta(minutes=2)
    assert await say(greeted, "rahmat", sent_at=sent) == talk.Turn("")
    assert (await say(greeted, "ha", sent_at=sent)).reply == pc._REPLIES[pc.ON_WAY]


async def test_yes_to_newer_priority_question_is_not_taken(cenv):  # noqa: F811
    await cenv.tick(NOW)
    await cenv.tick(NOW + timedelta(minutes=5))
    asked = {"status": "proposed", "proposed_at": at(22, "09:30").isoformat()}
    state.save({DAY: {"tetamura": asked}}, DAY)
    assert await say(cenv, "ha", minute=31, person=TETAMURABONU) is None
    assert (await say(cenv, "yoʻldaman", minute=31, person=TETAMURABONU)).reply
    state.save({DAY: {"tetamura": {**asked, "proposed_at": at(22, "08:00").isoformat()}}}, DAY)
    await pc._set(cenv.db, DAY, TETAMURA, status=pc.ASKED)
    await talk._save(cenv.db, DAY, TETAMURA, is_open=1)
    assert (await say(cenv, "ha", minute=32, person=TETAMURABONU)).reply


async def test_old_talk_is_deleted_next_day(greeted):
    await talk.said(greeted.db, SIGMON, "Sigmona, salom?", at(23, "09:00"), 7)
    days = [r["day"] for r in greeted.db.conn.execute("SELECT day FROM attendance_presence_talk")]
    assert days == ["2026-12-23"]


async def test_greeting_never_mentions_office_or_attendance():
    for bad in ("Sigmona, ofisga kelyapsizmi?", "Sigmona, kechikmayapsizmi?", "Salom, qalaysiz?", "Sigmona, salom."):
        text = await talk.greeting(SIGMON, NOW, [], ai(bad))
        assert text != bad and text.startswith("Sigmona,") and "?" in text
    good = "Sigmona, assalomu alaykum! Kecha charchamadingizmi?"
    assert await talk.greeting(SIGMON, NOW, [], ai(good)) == good
    assert "dars" in await talk.greeting(TETAMURABONU, at(21, "14:05"), [], no_ai)
    assert "dars" not in await talk.greeting(TETAMURABONU, NOW, [], no_ai)


async def test_unrelated_message_reaches_the_next_handler(greeted, monkeypatch):
    from types import SimpleNamespace as NS

    from src import database_pool
    monkeypatch.setattr(database_pool, "db_pool", greeted.db)
    monkeypatch.setattr(handler, "get_local_now", lambda: NOW + timedelta(minutes=2))
    monkeypatch.setitem(talk.listen.__kwdefaults__, "generate", no_ai)
    dispatcher, passed, replies = Dispatcher(), [], []
    handler.register_presence_chat_handlers(dispatcher)

    async def next_handler(message):
        passed.append(message.text)
    dispatcher.message.register(next_handler)

    async def answer(text, **kw):
        replies.append((text, kw["reply_markup"]))
        return NS(message_id=900)
    for text in ("vazifalarimni ber", "yaxshi rahmat", "ofisdaman"):
        message = NS(text=text, from_user=NS(id=SIGMONA, is_bot=False), chat=NS(id=SIGMONA, type="private"),
                     reply_to_message=None, date=NOW + timedelta(minutes=2), answer=answer)
        assert await dispatcher.message.trigger(message) is not UNHANDLED
    assert passed == ["vazifalarimni ber"] and len(replies) == 2
    assert replies[0][1] is None and replies[1][1].keyboard[0][0].request_location
