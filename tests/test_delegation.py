"""Synthetic assignments only, with no Telegram or CRM traffic."""
from datetime import datetime, timedelta
from itertools import count

import pytest

from src.handlers import delegation as h
from src.services.core import delegation as d


def test_real_tashkent_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DB", tmp_path / "test.db")
    due = (d.now() + timedelta(days=1)).strftime(d.FMT)
    assert d.process(1, "test", new=(2, "Test", due, "Test", "PDF"))[0] == 2
    with pytest.raises(ValueError):
        d.deadline(d.now().strftime(d.FMT), d.now())


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DB", tmp_path / "jobs.db")
    monkeypatch.setattr(d, "now", lambda: datetime(2030, 1, 7, 10))
    monkeypatch.setattr(h, "roster", lambda: {
        i: {"name": "Test", "key": str(i)} for i in (2, 3)
    })
    seq = count()

    def invoke(uid, text, cmd="v", key=None):
        return h.command(uid, key or str(next(seq)), cmd, text, lambda x: x == 1)

    assert invoke(1, "2 | 2030-01-07 14:00 | maket | PDF", "vazifa", "create")[0] == 2
    return invoke


def test_training_requires_worker_and_correct_deadline(run):
    run(1, "2 | 2030-01-07 14:00 | SINOV-7 Test | Kartadagi muddatni YYYY-MM-DD HH:MM shaklida yozing", "vazifa")
    for step in ["ol", "tushundim sana va vaqt", "roziman", "boshladim karta ochildi"]:
        run(2, "2 " + step)
    with pytest.raises(ValueError):
        run(2, "2 topshirdim 2030-01-07 14:01")
    with pytest.raises(ValueError):
        run(3, "2 topshirdim 2030-01-07 14:00")
    assert "ishda" in run(1, "2")[1]
    peer, card = run(2, "2 topshirdim 2030-01-07 14:00")
    assert peer == 1 and "Oisha qabul qildi" in card and "yopildi" in card


def test_review(run):
    for step in ["ol", "tushundim PDF maket", "roziman", "tosiq fayl kerak",
                 "boshladim fayl keldi"]:
        assert run(2, "1 " + step)[0] == 1
    with pytest.raises(ValueError):
        run(2, "1 topshirdim Tayyor!")
    assert run(2, "1 topshirdim PDF link")[0] == 1
    with pytest.raises(ValueError):
        run(2, "1 qabul OKOK")
    assert "olindi" in run(1, "1 qaytar rang xato")[1]
    for step in ["tushundim rang", "roziman", "boshladim dizayn", "topshirdim link"]:
        run(2, "1 " + step)
    assert "yopildi" in run(1, "1 qabul rang mos")[1]
    assert "/v 1</code>" not in run(2, "", "nazorat")[1]
    with pytest.raises(ValueError):
        run(1, "1 izoh test")


def test_scope_and_replay(run):
    assert run(1, "2 | 2030-01-07 14:00 | maket | PDF", "vazifa", "create")[0] is None
    assert "/v 2</code>" not in run(1, "", "nazorat")[1]
    for uid, action in [(3, "1"), (1, "1 ol"), (2, "1 roziman"),
                        (2, "1 topshirdim"), (2, "1 tushundim OKOK")]:
        with pytest.raises(ValueError):
            run(uid, action)
    assert "/v 1</code>" not in run(3, "", "nazorat")[1]
    assert run(2, "1 savol ertaga?")[0] == 1
    assert "Muddat: ertaga 10:00" in run(1, "1 muddat 2030-01-08 10:00")[1]


def test_reminder(run, monkeypatch):
    assert not h.alerts()
    start = d.now()
    monkeypatch.setattr(d, "now", lambda: start + timedelta(hours=5))
    sent = h.alerts()
    assert {batch.uid for batch in sent} == {1, 2}
    assert all("vaqti oʻtdi" in batch.text() and "Mezon" not in batch.text() for batch in sent)
    assert not h.alerts()
    monkeypatch.setattr(d, "now", lambda: start + timedelta(hours=10))
    run(2, "1 ol")
    assert not h.alerts()


@pytest.mark.asyncio
async def test_dispatch_private_only_and_failed_delivery(run):
    from unittest.mock import AsyncMock

    from aiogram import Bot, Dispatcher
    from aiogram.types import Update

    bot = AsyncMock(spec=Bot)
    bot.id = 101
    bot.send_message.side_effect = RuntimeError("synthetic outage")
    dp = Dispatcher()
    h.register(dp, lambda uid: uid == 1)

    async def feed(kind):
        update = Update.model_validate({"update_id": 99, "message": {
            "message_id": 90, "date": 1894000000, "text": "/v 1 ol",
            "from": {"id": 2, "is_bot": False, "first_name": "Test"},
            "chat": {"id": 2 if kind == "private" else -5, "type": kind},
        }}, context={"bot": bot})
        await dp.feed_update(bot, update)

    await feed("group")
    bot.send_message.assert_not_called()
    await feed("private")
    assert "yetkazish tasdiqlanmadi" in bot.await_args.args[0].text
    assert "olindi" in run(1, "1")[1]
    await feed("private")
    bot.send_message.assert_awaited_once()
