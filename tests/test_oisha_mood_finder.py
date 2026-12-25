"""Telegram qidiruvidan GIF topish: tekshiruv, zaxira, takrorlanmaslik. Tarmoqsiz."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.oisha_mood import GLAD, MOODS, SAD, MoodStore, finder, sender

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 20_000


def _doc(number, mime="video/mp4", size=20_000):
    return SimpleNamespace(result=SimpleNamespace(document=SimpleNamespace(id=number, mime_type=mime, size=size)))


class Client:
    def __init__(self, *documents):
        self.documents, self.queries, self.downloads = documents, [], 0

    async def inline_query(self, bot, query):
        assert bot == "gif"
        self.queries.append(query)
        return list(self.documents)

    async def download_media(self, document, target):
        self.downloads += 1
        return MP4


@pytest.fixture
def store(tmp_path):
    return MoodStore(tmp_path / "mood.db")


def test_every_mood_has_queries_and_a_meaning():
    assert set(finder.QUERIES) == set(MOODS) == set(finder._MEANING)


def test_only_suitable_gif_is_kept_and_never_looked_at_twice(store):
    client, check = Client(_doc(1), _doc(2)), AsyncMock(side_effect=[False, True])
    assert asyncio.run(finder.find_one(client, GLAD, store, check))
    assert store.count_found(GLAD) == 1 and client.queries[0] in finder.QUERIES[GLAD]
    assert asyncio.run(finder.find_one(client, GLAD, store, check)) is False
    assert client.downloads == 2 and check.await_count == 2


def test_wrong_type_and_size_are_ignored(store):
    client = Client(_doc(1, mime="image/gif"), _doc(2, size=9_000_000), _doc(3, size=10), SimpleNamespace(result=None))
    assert asyncio.run(finder.find_one(client, GLAD, store, AsyncMock(return_value=True))) is False
    assert client.downloads == 0


def test_silent_judge_keeps_nothing_and_allows_a_later_try(store):
    client = Client(_doc(1))
    assert asyncio.run(finder.find_one(client, SAD, store, AsyncMock(return_value=None))) is None
    assert store.count_found(SAD) == 0
    assert asyncio.run(finder.find_one(client, SAD, store, AsyncMock(return_value=True)))


def test_daily_limit(store):
    assert store.start_check("1", 1) and not store.start_check("2", 1)


def test_refill_fills_every_mood_and_stops_without_a_judge(store, monkeypatch):
    monkeypatch.setattr(finder.asyncio, "sleep", AsyncMock())
    client = Client(*(_doc(i) for i in range(60)))
    assert asyncio.run(finder.refill(client, store, AsyncMock(return_value=True)))
    assert [store.count_found(m) for m in MOODS] == [finder.POOL] * len(MOODS)
    store.take_found(GLAD)
    assert not asyncio.run(finder.refill(client, store, AsyncMock(return_value=None)))


@pytest.mark.parametrize("answer,expected", [("OK", True), ("ok.", True), ("NO", False), ("OK but rude", False), ("", None)])
def test_judge_reads_one_word(monkeypatch, tmp_path, answer, expected):
    from src.services.core.business_reply import media
    from src.services.core.telegram_mcp.attachments import convert

    async def sheet(source, folder):
        (folder / "k.jpg").write_bytes(b"jpg")
        return folder / "k.jpg"

    monkeypatch.setattr(convert, "contact_sheet", sheet)
    monkeypatch.setattr(media, "gemini", AsyncMock(return_value=answer))
    monkeypatch.setattr(media, "_extract", AsyncMock(return_value=""))
    assert asyncio.run(finder.judge(MP4, GLAD)) is expected


def _send(store, api):
    return asyncio.run(sender.send_with_mood(GLAD, 1, "Tayyor", asked=True, store=store, api=api))


def test_avatar_goes_unless_search_is_switched_on(store, monkeypatch):
    monkeypatch.setenv("OISHA_MOOD_GIF", "1")
    monkeypatch.setenv("OISHA_MOOD_SEARCH", "1")
    monkeypatch.setattr(sender, "allowed_chats", lambda: frozenset({1}))
    store.add_found(GLAD, MP4)
    sent = []

    async def api(payload, media):
        sent.append(media)
        return {"ok": True, "result": {}}

    avatar = (sender.GIF_DIR / f"{GLAD}.mp4").read_bytes()
    assert _send(store, api) and _send(store, api) and sent == [MP4, avatar]
    store.add_found(GLAD, MP4)
    monkeypatch.delenv("OISHA_MOOD_SEARCH")
    assert _send(store, api) and sent[-1] == avatar


def test_refused_found_gif_falls_back_to_the_avatar(store, monkeypatch):
    monkeypatch.setenv("OISHA_MOOD_GIF", "1")
    monkeypatch.setenv("OISHA_MOOD_SEARCH", "1")
    monkeypatch.setattr(sender, "allowed_chats", lambda: frozenset({1}))
    store.add_found(GLAD, MP4)
    replies, sent = [{"ok": False, "description": "bad"}, {"ok": True, "result": {}}], []

    async def api(payload, media):
        sent.append(media)
        return replies.pop(0)

    assert _send(store, api) and sent[0] == MP4 and sent[1] != MP4
