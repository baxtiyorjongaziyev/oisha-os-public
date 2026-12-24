"""Mr.Jon koʻnikma sikli: qoralama -> egasi javobi -> dars."""
import asyncio

import pytest

from src.services.core.business_reply import lessons


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    lessons._drafts.clear()
    monkeypatch.setattr(lessons, "_lessons", [])
    lessons.stats.update(tries=0, hits=0, misses=0)
    saved = []

    async def fake_save(chat_id, client_text, draft, owner_reply):
        lessons._lessons.append((lessons.style_memory._tokens(client_text), draft, owner_reply))
        saved.append((chat_id, draft, owner_reply))

    monkeypatch.setattr(lessons, "_save", fake_save)
    return saved


def test_same_reply_counts_as_hit(_reset):
    lessons.remember_draft(1, "logo narxi qancha", "Logo 5 mln dan boshlanadi")
    result = asyncio.run(lessons.on_owner_reply(1, "Logo 5 mln dan boshlanadi"))
    assert result == "hit"
    assert lessons.stats["hits"] == 1
    assert _reset == []


def test_different_reply_saved_as_lesson(_reset):
    lessons.remember_draft(2, "logo narxi qancha", "Assalomu alaykum! Logo narxi loyihaga bogʻliq.")
    result = asyncio.run(lessons.on_owner_reply(2, "Qoʻngʻiroq qilaymi, 2 daqiqada tushuntiraman"))
    assert result == "miss"
    assert _reset and _reset[0][0] == 2


def test_no_draft_no_lesson(_reset):
    assert asyncio.run(lessons.on_owner_reply(3, "salom")) is None


def test_relevant_returns_similar_lesson(_reset):
    lessons.remember_draft(4, "logo narxi qancha turadi", "Uzun rasmiy javob")
    asyncio.run(lessons.on_owner_reply(4, "Qisqa: qoʻngʻiroq qilaman"))
    found = asyncio.run(lessons.relevant("logo narxi"))
    assert found and "Baxtiyorjon aslida" in found[0]
    assert asyncio.run(lessons.relevant("butunlay boshqa mavzu")) == []
