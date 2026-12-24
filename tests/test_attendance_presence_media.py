"""Oisha davomat javobini kirillcha, shaxsiy chatda, ovoz va rasmda ham tushunadi."""
from types import SimpleNamespace as NS

import pytest

from src.handlers import presence_chat_reply as handler
from src.services.core.attendance import presence_chat as pc, presence_talk as talk
from tests.test_attendance_auto import env  # noqa: F401
from tests.test_attendance_presence_chat import SIGMONA, ai, at, cenv, msg, no_ai  # noqa: F401

NOW = at(22, "10:06")


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(handler, "get_local_now", lambda: NOW)
    monkeypatch.setattr(pc.understand, "__defaults__", (no_ai,))
    monkeypatch.setattr(pc.record_answer, "__kwdefaults__", {"generate": no_ai, "rules": True})
    monkeypatch.setitem(talk.listen.__kwdefaults__, "generate", no_ai)


async def answer(m, db):
    person = handler.private_person(m)
    return person is not None and await handler.handle_private_answer(m, person, db)


def private(text, uid=SIGMONA):
    m = msg(text, uid=uid, chat=uid)
    m.chat.type, m.replies = "private", []

    async def reply(text, **_kw):
        m.replies.append(text)
        return NS(message_id=900)
    m.reply = m.answer = reply
    return m


def media(kind, uid=SIGMONA, **kw):
    m = msg(None, uid=uid, **kw)
    setattr(m, kind, object())
    return m


def recognised(monkeypatch, text):
    opened = []

    async def see(message):
        opened.append(message)
        return text
    monkeypatch.setattr(handler, "_see_and_hear", see)
    return opened


@pytest.mark.parametrize("text,status", [
    ("Келдим", pc.OFFICE), ("офисдаман", pc.OFFICE), ("йўлдаман", pc.ON_WAY), ("касалман", pc.SICK),
])
def test_cyrillic(text, status):
    assert pc.by_rules(text) == status


async def test_private_keldim_before_question_stops_nagging(cenv):  # noqa: F811
    m = private("Келдим")
    assert await answer(m, cenv.db)
    assert "jonli lokatsiyangizni" in m.replies[0].lower() and "«📍 Keldim» tugmasini" in m.replies[0]
    row = await pc.get(cenv.db, "2026-12-22", SIGMONA)
    assert row["status"] == pc.OFFICE and row["message_id"] is None
    assert cenv.db.conn.execute("SELECT COUNT(*) FROM attendance_events").fetchone()[0] == 0


async def test_private_filter_is_narrow(cenv):  # noqa: F811
    for m in (private("mijoz keldi"), private("mijozga borib keldim, shartnoma tayyor"), private("/keldim"),
              private("Келдим", uid=5)):
        assert not await answer(m, cenv.db)


async def test_voice_in_private_talk(cenv, monkeypatch):  # noqa: F811
    opened = recognised(monkeypatch, "Yoʻldaman, oʻn daqiqada yetaman")
    m = private(None)
    m.voice = object()
    assert not await answer(m, cenv.db) and not opened  # savol berilmagan
    await cenv.tick(NOW)
    assert await answer(m, cenv.db) and len(opened) == 1
    assert (await pc.get(cenv.db, "2026-12-22", SIGMONA))["status"] == pc.ON_WAY


async def ask_in_topic(cenv):  # noqa: F811
    """Shaxsiy chat yopiq xodimdan guruhdagi oʻz mavzusida soʻraladi."""
    cenv.bot.blocked = {SIGMONA}
    await cenv.tick(NOW)


async def test_group_file_is_not_opened_when_asked_in_private(cenv, monkeypatch):  # noqa: F811
    opened = recognised(monkeypatch, "Yoʻldaman")
    await cenv.tick(NOW)
    assert not await handler.media_answer(media("voice"), cenv.db) and not opened


async def test_voice_answer(cenv, monkeypatch):  # noqa: F811
    opened = recognised(monkeypatch, "Yoʻldaman, oʻn daqiqada yetaman")
    assert not await handler.media_answer(media("voice"), cenv.db) and not opened  # savol berilmagan
    await ask_in_topic(cenv)
    text = await handler.media_answer(media("voice"), cenv.db)
    assert text and len(opened) == 1
    m = private(None)
    m.voice = object()
    await handler.handle_media_answer(m, cenv.db, text)
    assert (await pc.get(cenv.db, "2026-12-22", SIGMONA))["status"] == pc.ON_WAY


async def test_photo_needs_ai_verdict_not_stray_words(cenv, monkeypatch):  # noqa: F811
    recognised(monkeypatch, "Skrinshot: onlayn uchrashuv, Keldim 10:09")
    await ask_in_topic(cenv)
    assert not await handler.media_answer(media("photo"), cenv.db)
    monkeypatch.setattr(pc.understand, "__defaults__", (ai('{"status":"office","reply":"Rahmat."}'),))
    assert "10:09" in await handler.media_answer(media("photo"), cenv.db)


async def test_unread_or_foreign_media_passes_through(cenv, monkeypatch):  # noqa: F811
    opened = recognised(monkeypatch, "")
    await ask_in_topic(cenv)
    assert not await handler.media_answer(media("voice"), cenv.db)
    assert not await handler.media_answer(media("voice", chat=-5), cenv.db)
    assert not await handler.media_answer(media("photo", reply_to=55), cenv.db)
    assert len(opened) == 1


async def test_real_telegram_message_reaches_reader(monkeypatch):
    """aiogram xabari oʻqish moduliga toʻgʻri shaklda (dict, eng katta rasm) boradi."""
    from aiogram import Bot
    from aiogram.types import File, Message

    from src.services.core.business_reply import media as reader

    got = {}

    async def download(files, item):
        got["item"], got["info"] = item, await files.call("getFile", {"file_id": item["file_id"]})
        return b"x", "photos/a.jpg"

    async def gemini(parts, *_):
        got["mime"] = parts[0]["inlineData"]["mimeType"]
        return "Keldim 10:09"

    async def get_file(_self, file_id, **_kw):
        return File(file_id=file_id, file_unique_id="u", file_path="photos/a.jpg")
    monkeypatch.setattr(reader, "download", download)
    monkeypatch.setattr(reader, "gemini", gemini)
    monkeypatch.setattr(Bot, "get_file", get_file)
    size = {"file_unique_id": "u", "width": 1, "height": 1}
    m = Message.model_validate({
        "message_id": 1, "date": 0, "chat": {"id": -1, "type": "supergroup"},
        "photo": [{"file_id": "small", **size}, {"file_id": "big", **size}],
    }).as_(Bot("1:" + "a" * 35))
    assert await handler._see_and_hear(m) == "Keldim 10:09"
    assert got["item"]["file_id"] == "big" and got["info"]["file_path"] == "photos/a.jpg"
    assert got["mime"] == "image/jpeg"
