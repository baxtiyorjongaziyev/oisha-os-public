"""Only synthetic accounts, local temporary SQLite and mocked Telegram updates."""
from contextlib import closing
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Update

from src.handlers import delegation as h
from src.services.core import delegation as d


def admin(uid):
    return uid == 1


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DB", tmp_path / "synthetic.db")
    monkeypatch.setattr(d, "now", lambda: datetime(2030, 1, 7, 10))
    monkeypatch.setattr(h, "roster", lambda: {i: {"name": "Worker", "key": str(i)} for i in (2, 3)})
    for i in (1, 2):
        d.process(1, f"make{i}", new=(2, "Worker", "2030-01-07 14:00", "layout", "PDF"))
    monkeypatch.setattr(d, "now", lambda: datetime(2030, 1, 7, 15))


@pytest.mark.asyncio
async def test_reminder_failure_is_visible_and_not_retried_or_accepted(jobs, monkeypatch):
    bot = AsyncMock(spec=Bot)
    monkeypatch.setattr(h, "send_with_mood", AsyncMock(return_value=True))
    worker, boss = h.alerts()
    assert worker.uid == 2 and boss.uid == 1
    assert d.unconfirmed(1) == {1, 2}
    bot.send_message.side_effect = RuntimeError("offline")
    assert not await h.send_card(bot, 2, worker.text(), admin, worker.receipts(), h.WAITING)
    assert "yuborish tasdiqlanmadi" in boss.text()
    assert d.unconfirmed(1) == {1, 2} and not d.unconfirmed(2)
    assert not h.alerts()
    assert "hali olinmagan" in h.command(1, "show", "v", "1", admin)[1]
    bot.send_message.side_effect = [TelegramBadRequest(method=None, message="html"), None]
    assert await h.send_card(bot, 2, worker.text(), admin, worker.receipts(), h.WAITING)
    assert not d.unconfirmed(1)
    assert "hali olinmagan" in h.command(1, "show", "v", "1", admin)[1]
    buttons = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    assert [b.callback_data for row in buttons for b in row] == ["job:ol:1", "job:ol:2"]
    h.send_with_mood.assert_not_awaited()


def test_interrupted_claim_survives_until_worker_delivery_without_backfill(jobs, monkeypatch):
    assert not d.unconfirmed(1)
    d.record_delivery(2, [1, 2], True)
    worker, _ = h.alerts()  # Simulate shutdown with no Telegram call and no boss digest.
    assert d.unconfirmed(1) == set(worker.receipts()) == {1, 2}
    assert not h.alerts()
    monkeypatch.setattr(d, "now", lambda: datetime(2030, 1, 8, 8))
    assert "№1, №2" in h.command(1, "look", "nazorat", "", admin)[1]
    assert "tasdiqlanmadi" not in h.command(2, "own", "nazorat", "", admin)[1]
    d.record_delivery(2, [1], True)
    body = h.command(1, "again", "nazorat", "", admin)[1]
    assert "№1" not in body and "№2" in body
    assert "hali olinmagan" in body
    h.command(2, "ack", "v", "2 ol", admin)
    assert "tasdiqlanmadi" not in h.command(1, "checked", "nazorat", "", admin)[1]


def test_reservation_and_daily_claim_roll_back_together(jobs, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic write error")

    with monkeypatch.context() as patch:
        patch.setattr(d, "write_delivery", fail)
        with pytest.raises(RuntimeError, match="synthetic write error"):
            h.alerts()
    assert not d.unconfirmed(1)
    assert len(h.alerts()) == 2
    assert d.unconfirmed(1) == {1, 2}


def test_only_visible_worker_receipts_reserved(jobs, monkeypatch):
    monkeypatch.setattr(h.dg, "MAX_ITEMS", 1)
    worker, _ = h.alerts()
    assert worker.receipts() == [1]
    assert d.unconfirmed(1) == {1}


@pytest.mark.asyncio
async def test_worker_opening_list_clears_failed_send_but_is_not_acknowledgement(jobs):
    d.record_delivery(2, [1, 2], False)
    assert d.unconfirmed(1) == {1, 2}
    bot = AsyncMock(spec=Bot)
    bot.id = 101
    dp = Dispatcher()
    h.register(dp, admin)
    update = Update.model_validate({"update_id": 22, "message": {
        "message_id": 22, "date": 1894000000, "text": "/nazorat",
        "from": {"id": 2, "is_bot": False, "first_name": "Worker"},
        "chat": {"id": 2, "type": "private"},
    }}, context={"bot": bot})
    await dp.feed_update(bot, update)
    assert not d.unconfirmed(1)
    assert "hali olinmagan" in h.command(1, "show", "v", "1", admin)[1]


@pytest.mark.asyncio
async def test_only_assigned_worker_can_acknowledge_once_in_dm(jobs):
    bot = AsyncMock(spec=Bot)
    bot.id = 101
    dp = Dispatcher()
    h.register(dp, admin)

    async def press(uid, key, chat="private"):
        update = Update.model_validate({"update_id": 1, "callback_query": {
            "id": key, "chat_instance": "synthetic", "data": "job:ol:1",
            "from": {"id": uid, "is_bot": False, "first_name": "Worker"},
            "message": {"message_id": 5, "date": 1894000000, "text": "Pending",
                        "chat": {"id": uid if chat == "private" else -1, "type": chat}},
        }}, context={"bot": bot})
        await dp.feed_update(bot, update)

    for actor in (1, 3, 4):
        await press(actor, str(actor))
    await press(2, "group", "group")
    bot.send_message.assert_not_called()
    assert "hali olinmagan" in h.command(1, "show", "v", "1", admin)[1]
    await press(2, "single")
    await press(2, "single")
    await press(2, "second")
    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.args[0] == 1
    assert "/v 1 savol" in bot.send_message.await_args.args[1]
    with closing(d.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM history WHERE action='ol' AND actor=2 AND job=1").fetchone()[0] == 1
    pending = []
    h.command(2, "list", "nazorat", "", admin, pending)
    assert pending == [2]


def test_supervisor_cannot_implicitly_acknowledge_or_receive_worker_buttons(jobs):
    pending = []
    h.command(1, "list", "nazorat", "", admin, pending)
    h.command(1, "show", "v", "1", admin, pending)
    assert not pending
    for key, text in [("change", "1 muddat 2030-01-08 11:00"), ("reply", "1 izoh details")]:
        assert "hali olinmagan" in h.command(1, key, "v", text, admin)[1]
    h.command(2, "ask", "v", "1 savol reason", admin)
    assert "hali olinmagan" in h.command(1, "reply2", "v", "1 izoh answer", admin)[1]
    h.command(2, "ack", "v", "1 ol", admin)
    assert "olindi" in h.command(1, "change2", "v", "1 muddat 2030-01-09 11:00", admin)[1]
    peer, _ = h.command(1, "create", "vazifa", "2 | 2030-01-08 09:00 | print | PNG", admin, pending)
    assert peer == 2 and pending == [3]
