"""Holat GIF'lari: qachon ketadi, kimga ketmaydi va chastotasi. Hammasi sintetik, tarmoqsiz."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.handlers import delegation as h
from src.handlers import oisha_mood as handler
from src.services.core.oisha_mood import (
    BUSY, CALM, GLAD, MOODS, SAD, SLEEP, WAITING, MoodStore, current_mood, sender, wants_mood,
)
from src.services.core.oisha_mood.store import SALE_GIFS
from src.services.core.telegram_mcp.approval_ui import TelegramApprovalNotifier
from src.time_utils import is_quiet_hours as real_quiet_hours

TEAM, CLIENT = -100, 555


class Api:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def __call__(self, payload, media):
        self.calls.append((payload, media))
        reply = self.replies.pop(0) if self.replies else {"ok": True, "result": {"animation": {"file_id": "F1"}}}
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def mood(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_MOOD_GIF", "1")
    monkeypatch.setattr(sender, "allowed_chats", lambda: frozenset({1, TEAM}))
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda *a, **k: False)
    clock = SimpleNamespace(now=1_000_000.0)
    store = MoodStore(tmp_path / "mood.db", clock=lambda: clock.now)
    return SimpleNamespace(store=store, clock=clock)


def send(mood, api, name=GLAD, chat=1, text="<b>Tayyor</b>", **kw):
    return asyncio.run(sender.send_with_mood(name, chat, text, store=mood.store, api=api, **kw))


def test_every_mood_has_a_small_mp4():
    for name in {*MOODS, *SALE_GIFS}:
        data = (sender.GIF_DIR / f"{name}.mp4").read_bytes()
        assert data[4:8] == b"ftyp" and len(data) < 300_000


def test_text_travels_as_caption_and_file_is_uploaded_once(mood):
    api = Api()
    assert send(mood, api, reply_to=7, thread_id=9)
    payload, media = api.calls[0]
    assert media and payload["caption"] == "<b>Tayyor</b>" and payload["message_thread_id"] == 9
    assert payload["reply_parameters"]["message_id"] == 7
    assert send(mood, api, chat=TEAM)
    assert api.calls[1][1] is None and api.calls[1][0]["animation"] == "F1"


def test_client_gets_a_gif_only_when_asked_and_never_internal_moods(mood):
    api = Api()
    assert not any(send(mood, api, name=name, chat=CLIENT) for name in MOODS)
    assert not send(mood, api, name=SAD, chat=CLIENT, asked=True)
    assert not send(mood, api, name=WAITING, chat=CLIENT, asked=True)
    assert not send(mood, api, chat="@mijoz", asked=True)
    assert api.calls == []
    assert send(mood, api, name=SLEEP, chat=CLIENT, asked=True)
    assert not send(mood, api, name=SLEEP, chat=CLIENT, asked=True)  # ketma-ket soʻrasa matn ketadi
    mood.clock.now += 31
    assert send(mood, api, name=SLEEP, chat=CLIENT, asked=True)


def test_client_is_not_told_about_internal_trouble(mood, monkeypatch):
    monkeypatch.setattr("src.time_utils.is_quiet_hours", real_quiet_hours)
    day = datetime(2030, 1, 7, 11)
    for name in (SAD, WAITING):
        mood.store.record(name)
        shown, text = current_mood(mood.store, day, public=True)
        assert shown == BUSY and "xato" not in text
    mood.store.record(GLAD)
    assert current_mood(mood.store, day, public=True)[0] == GLAD


def test_one_gif_per_three_hours_and_three_per_day(mood):
    api, sent = Api(), []
    for _ in range(9):
        sent.append(send(mood, api))
        mood.clock.now += 1.5 * 3600
    assert sent == [True, False, True, False, True, False, False, False, False]
    assert send(mood, api, asked=True)  # odam oʻzi soʻrasa chegara yoʻq


def test_every_sale_gets_a_different_gif_but_never_outside_the_team(mood, monkeypatch):
    api = Api(*({"ok": True, "result": {}} for _ in range(3)))
    assert all(send(mood, api, chat=TEAM, sale=True) for _ in range(3))
    assert {media for _, media in api.calls} == {(sender.GIF_DIR / f"{n}.mp4").read_bytes() for n in SALE_GIFS}
    assert send(mood, api, chat=TEAM)  # sotuv tabrigi oddiy holat GIFʼining navbatini olmaydi
    assert not send(mood, api, chat=CLIENT, sale=True)
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda *a, **k: True)
    assert not send(mood, api, chat=TEAM, sale=True)


def test_quiet_hours_and_switch(mood, monkeypatch):
    api = Api()
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda *a, **k: True)
    assert not send(mood, api) and send(mood, api, asked=True)
    monkeypatch.setenv("OISHA_MOOD_GIF", "0")
    assert not send(mood, api, asked=True)


def test_refused_gif_frees_the_slot_and_lets_text_go(mood):
    api = Api({"ok": False, "description": "Bad Request"}, httpx.ConnectError("x"))
    assert not send(mood, api) and not send(mood, api)
    assert send(mood, api)


def test_stale_file_id_is_replaced(mood):
    assert send(mood, Api())
    api = Api({"ok": False, "description": "wrong file identifier"})
    assert send(mood, api, chat=TEAM)
    assert api.calls[0][1] is None and api.calls[1][1]


def test_unknown_delivery_is_not_repeated_and_hides_the_url(mood):
    api = Api(httpx.ReadTimeout("https://api.telegram.org/botSECRET/sendAnimation"))
    with pytest.raises(sender.MoodDeliveryUnknown) as err:
        send(mood, api)
    assert "SECRET" not in str(err.value) and not send(mood, api)


def test_long_text_goes_without_gif(mood):
    api = Api()
    assert not send(mood, api, text="a" * 1025)
    assert send(mood, api, text="<i>" + "a" * 1024 + "</i>")


def test_current_mood_follows_last_event_then_the_clock(mood, monkeypatch):
    monkeypatch.setattr("src.time_utils.is_quiet_hours", real_quiet_hours)
    day, night, evening = (datetime(2030, 1, 7, hour) for hour in (11, 23, 20))
    assert [current_mood(mood.store, t)[0] for t in (day, night, evening)] == [BUSY, SLEEP, CALM]
    for name in (GLAD, WAITING, SAD):
        mood.store.record(name)
        assert current_mood(mood.store, night)[0] == name
    mood.clock.now += 25 * 60
    assert "25 daqiqa oldin" in current_mood(mood.store, day)[1]
    mood.clock.now += 3 * 3600
    assert current_mood(mood.store, day)[0] == BUSY


@pytest.mark.parametrize("text,expected", [
    ("/kayfiyat", True), ("/kayfiyat@jonairobot", True), ("Oisha, kayfiyating qanday?", True),
    ("Oyisha, bugun kayfiyating qanday?", True), ("@jonairobot kayfiyating qalay?", True),
    ("Ойша, кайфиятинг қандай?", True), ("Оиша, как настроение?", True), ("Kayfiyating qanday, Oisha?", True),
    ("Aisha, kayfiyating qanday?", False), ("/kayfiyat@boshqabot", False),
    ("Oisha kayfiyatingiz qalay", True), ("holating qanday", True),
    ("Mijozning kayfiyati qanday?", False), ("Loyiha holati qanday?", False), ("Oisha, sotuv qanday?", False), ("", False),
])
def test_question_is_recognised(text, expected):
    assert wants_mood(text) is expected


def _message(text, chat=1, kind="private"):
    return SimpleNamespace(text=text, chat=SimpleNamespace(id=chat, type=kind), message_id=5, answer=AsyncMock(),
                           from_user=SimpleNamespace(id=1, is_bot=False), message_thread_id=None)


def test_anyone_may_ask_but_groups_need_the_name():
    ask = lambda message: asyncio.run(handler.is_mood_question(message))  # noqa: E731
    assert ask(_message("kayfiyating qanday?", CLIENT)) and ask(_message("/kayfiyat", CLIENT))
    group = _message("kayfiyating qanday?", -555, "supergroup")
    assert not ask(group) and ask(_message("Oisha, kayfiyating qanday?", -555, "supergroup"))
    group.reply_to_message = SimpleNamespace(from_user=SimpleNamespace(username="jonairobot"))
    assert ask(group)


def test_stranger_and_team_get_different_words(monkeypatch, mood):
    gif = AsyncMock(return_value=True)
    monkeypatch.setattr(handler, "MoodStore", lambda: mood.store)
    monkeypatch.setattr(handler, "allowed_chats", lambda: frozenset({1}))
    monkeypatch.setattr(handler, "send_with_mood", gif)
    mood.store.record(SAD)
    for chat in (1, CLIENT):
        asyncio.run(handler.answer_mood(_message("/kayfiyat", chat)))
    assert gif.await_args_list[0].args[0] == SAD and gif.await_args_list[1].args[0] != SAD


def test_answer_falls_back_to_text(monkeypatch, mood):
    monkeypatch.setattr(handler, "MoodStore", lambda: mood.store)
    monkeypatch.setattr(handler, "send_with_mood", AsyncMock(return_value=False))
    message = _message("/kayfiyat")
    asyncio.run(handler.answer_mood(message))
    message.answer.assert_awaited_once()


def test_failed_action_notice_is_one_message(monkeypatch):
    notifier = TelegramApprovalNotifier("t", 1)
    notifier._send = AsyncMock()
    gif = AsyncMock(return_value=True)
    monkeypatch.setattr("src.services.core.oisha_mood.send_with_mood", gif)
    asyncio.run(notifier.notify_done("send_file", {"chat_id": 1}, "claude", False))
    assert gif.await_args.args[0] == SAD and not notifier._send.await_count
    asyncio.run(notifier.notify_done("send_file", {"chat_id": 1}, "claude", True))
    assert gif.await_count == 1 and notifier._send.await_count == 1


def test_delegation_uses_gif_instead_of_second_message(monkeypatch):
    bot = SimpleNamespace(send_message=AsyncMock())
    monkeypatch.setattr(h, "send_with_mood", AsyncMock(side_effect=[True, False]))
    for _ in range(2):
        assert asyncio.run(h.notify(bot, 1, "matn", lambda uid: True, options=h.DIGEST_OPTIONS, mood=WAITING))
    assert bot.send_message.await_count == 1
    assert h.is_accepted("3 qabul mezon mos") and not h.is_accepted("3 qaytar rang") and not h.is_accepted("3")
